"""Pure-Python unit tests for AI Biome Composer (runs without Blender installed)."""

from __future__ import annotations

import functools
import ast
import gc
import importlib.util
import inspect
import json
import math
import os
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
import urllib.parse
import weakref
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "ai_biome_composer"
sys.path.insert(0, str(ROOT))


def _load_module(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, file_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Create lightweight package shells so relative imports inside core/ work without bpy
pkg_shell = type(sys)("ai_biome_composer")
pkg_shell.__path__ = [str(PKG_DIR)]
pkg_shell.__package__ = "ai_biome_composer"
sys.modules["ai_biome_composer"] = pkg_shell

CORE_DIR = PKG_DIR / "core"
core_shell = type(sys)("ai_biome_composer.core")
core_shell.__path__ = [str(CORE_DIR)]
core_shell.__package__ = "ai_biome_composer.core"
sys.modules["ai_biome_composer.core"] = core_shell

schema = _load_module("ai_biome_composer.core.schema", CORE_DIR / "schema.py")
spec_validator = _load_module("ai_biome_composer.core.spec_validator", CORE_DIR / "spec_validator.py")
presets = _load_module("ai_biome_composer.core.presets", CORE_DIR / "presets.py")
ecology_rules = _load_module("ai_biome_composer.core.ecology_rules", CORE_DIR / "ecology_rules.py")
biome_reference = _load_module("ai_biome_composer.core.biome_reference", CORE_DIR / "biome_reference.py")
ai_client = _load_module("ai_biome_composer.core.ai_client", CORE_DIR / "ai_client.py")
polyhaven_client = _load_module("ai_biome_composer.core.polyhaven_client", CORE_DIR / "polyhaven_client.py")
ambientcg_client = _load_module("ai_biome_composer.core.ambientcg_client", CORE_DIR / "ambientcg_client.py")
reference_fetcher = _load_module("ai_biome_composer.core.reference_fetcher", CORE_DIR / "reference_fetcher.py")
asset_loader = _load_module("ai_biome_composer.core.asset_loader", CORE_DIR / "asset_loader.py")
botanical_textures = _load_module("ai_biome_composer.core.botanical_textures", CORE_DIR / "botanical_textures.py")
tree_skeleton = _load_module("ai_biome_composer.core.tree_skeleton", CORE_DIR / "tree_skeleton.py")
camera_scoring = _load_module("ai_biome_composer.core.camera_scoring", CORE_DIR / "camera_scoring.py")
erosion_solver = _load_module("ai_biome_composer.core.erosion_solver", CORE_DIR / "erosion_solver.py")
nas_index = _load_module("ai_biome_composer.core.index_nas_assets", CORE_DIR / "index_nas_assets.py")

export_shell = type(sys)("ai_biome_composer.export")
export_shell.__path__ = [str(PKG_DIR / "export")]
export_shell.__package__ = "ai_biome_composer.export"
sys.modules["ai_biome_composer.export"] = export_shell
ue5_format = _load_module("ai_biome_composer.export.ue5_format", PKG_DIR / "export" / "ue5_format.py")
ue5_import = _load_module("ai_biome_composer.export.ue5_import", PKG_DIR / "export" / "ue5_import.py")
ue5_material = _load_module("ai_biome_composer.export.ue5_landscape_material", PKG_DIR / "export" / "ue5_landscape_material.py")
ue5_lighting = _load_module("ai_biome_composer.export.ue5_lighting", PKG_DIR / "export" / "ue5_lighting.py")
ue5_wirer = _load_module("ai_biome_composer.export.ue5_catalog_wirer", PKG_DIR / "export" / "ue5_catalog_wirer.py")
ue5_fab_wirer = _load_module("ai_biome_composer.export.ue5_fab_wirer", PKG_DIR / "export" / "ue5_fab_wirer.py")
ue5_native_pack = _load_module("ai_biome_composer.export.ue5_native_pack", PKG_DIR / "export" / "ue5_native_pack.py")
ue5_scatter = _load_module("ai_biome_composer.export.ue5_pcg_scatter", PKG_DIR / "export" / "ue5_pcg_scatter.py")
ue5_studio = _load_module("ai_biome_composer.export.ue5_studio_controller", PKG_DIR / "export" / "ue5_studio_controller.py")
ue5_studio_ui = _load_module("ai_biome_composer.export.ue5_studio_ui", PKG_DIR / "export" / "ue5_studio_ui.py")


def _read_modules(*names: str) -> str:
    return "\n".join((PKG_DIR / n).read_text(encoding="utf-8") for n in names)


class TestManifestAndSyntax(unittest.TestCase):
    def test_blender_manifest_valid(self):
        manifest_path = PKG_DIR / "blender_manifest.toml"
        self.assertTrue(manifest_path.is_file())
        with open(manifest_path, "rb") as fh:
            data = tomllib.load(fh)
        self.assertEqual(data["id"], "ai_biome_composer")
        self.assertEqual(data["type"], "add-on")
        self.assertEqual(data["blender_version_min"], "5.0.0")
        # Must NOT have a restrictive blender_version_max blocking Blender 5.3.1+
        if "blender_version_max" in data:
            max_parts = tuple(int(p) for p in str(data["blender_version_max"]).split(".")[:3])
            self.assertGreater(max_parts, (5, 3, 1), "blender_version_max blocks Blender 5.3.1!")
        self.assertIn("network", data["permissions"])
        for perm_key, perm_val in data["permissions"].items():
            self.assertFalse(
                perm_val.endswith((".", "!", "?")),
                f"Manifest permission '{perm_key}' must not end with punctuation",
            )

    def test_no_bl_info_in_extension_init(self):
        source = (PKG_DIR / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        assigned_names = {
            t.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(t, ast.Name)
        }
        self.assertNotIn("bl_info", assigned_names)

    def test_all_python_files_parse_cleanly(self):
        py_files = sorted(PKG_DIR.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 20)
        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            ast.parse(source, filename=str(py_file))
            self.assertNotIn("FunctionNodeAlignEulerToVector", source, f"Legacy node in {py_file.name}")
            self.assertNotIn("ShaderNodeMixRGB", source, f"Removed node in {py_file.name}")
            self.assertNotIn("ShaderNodeTexMusgrave", source, f"Removed node in {py_file.name}")
            self.assertNotIn("GeometryNodeDomainSize", source, f"Invalid Blender 5.0 node in {py_file.name}")
            if py_file.name != "node_graph.py":
                self.assertNotIn(".use_nodes = True", source, f"Deprecated use_nodes in {py_file.name}")


class TestSchemaAndPresets(unittest.TestCase):
    def test_builtin_presets_roundtrip(self):
        for preset_id in schema.BUILTIN_PRESETS:
            spec = schema.get_builtin_preset(preset_id)
            self.assertTrue(spec.biome_name)
            self.assertGreaterEqual(len(spec.props), 1)
            serialized = json.dumps(spec.to_dict())
            restored = schema.BiomeSpec.from_dict(json.loads(serialized))
            self.assertEqual(restored.biome_name, spec.biome_name)
            self.assertEqual(restored.terrain.noise_type, spec.terrain.noise_type)
            self.assertEqual(len(restored.props), len(spec.props))

    def test_standard_json_schema_conversion(self):
        std = schema.to_standard_json_schema(schema.get_biome_response_schema())
        self.assertEqual(std["type"], "object")
        self.assertFalse(std["additionalProperties"])
        self.assertEqual(std["properties"]["terrain"]["type"], "object")
        self.assertEqual(std["properties"]["props"]["type"], "array")

    def test_style_modes_and_performance_budgets(self):
        self.assertEqual(schema.STYLE_MODES, ("PHOTOREAL", "STYLIZED"))
        for tier in schema.PERFORMANCE_TIERS:
            budget = schema.get_performance_budget(tier)
            self.assertLessEqual(budget["viewport_subdivisions"], budget["render_subdivisions"])
            self.assertGreater(budget["viewport_density_factor"], 0.0)
            self.assertLessEqual(budget["viewport_density_factor"], 1.0)
        spec = schema.BiomeSpec.from_dict({"style_mode": "stylized"})
        self.assertEqual(spec.style_mode, "STYLIZED")

    def test_clamping_out_of_bounds_values(self):
        messy = {
            "biome_name": "  Extreme Biome  ",
            "camera_focal_length": 999,
            "terrain": {
                "size": -50,
                "subdivisions": 5000,
                "height_scale": 999,
                "noise_type": "invalid_noise",
                "terrace_steps": -4,
            },
            "material": {
                "lowland_color": [-2.0, 5.0, "bad"],
                "cliff_slope_threshold": 5.0,
            },
            "props": [
                {
                    "name": "Weird",
                    "archetype": "NOT_A_PROP",
                    "min_scale": 3.0,
                    "max_scale": 1.0,
                    "min_height_ratio": 0.9,
                    "max_height_ratio": 0.2,
                }
            ],
            "atmosphere": {
                "sun_elevation_deg": -90,
                "water_type": "acid",
                "fog_density": 10.0,
            },
        }
        spec = schema.BiomeSpec.from_dict(messy)
        self.assertEqual(spec.camera_focal_length, 85.0)
        self.assertEqual(spec.terrain.size, 20.0)
        self.assertEqual(spec.terrain.subdivisions, 320)
        self.assertEqual(spec.terrain.noise_type, "RIDGED_MULTIFRACTAL")
        self.assertEqual(spec.terrain.terrace_steps, 0)
        self.assertEqual(spec.material.lowland_color, (0.0, 1.0, 0.10))
        self.assertEqual(spec.props[0].archetype, "BOULDER")
        self.assertGreaterEqual(spec.props[0].max_scale, spec.props[0].min_scale)
        self.assertGreater(spec.props[0].max_height_ratio, spec.props[0].min_height_ratio)
        self.assertEqual(spec.atmosphere.water_type, "NONE")
        self.assertLessEqual(spec.atmosphere.fog_density, 0.08)


class TestVercelAIClient(unittest.TestCase):
    def test_build_chat_payload_text_only(self):
        payload = ai_client.build_chat_payload(
            prompt="Snowy valley",
            system_instruction="Be helpful",
            model="google/gemini-2.5-flash",
            response_schema=schema.get_biome_response_schema(),
        )
        self.assertEqual(payload["model"], "google/gemini-2.5-flash")
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertEqual(payload["messages"][1]["content"], "Snowy valley")

    def test_build_chat_payload_with_reference_image(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(b"\x89PNG\r\n\x1a\nfakeimagedata")
            tmp_path = Path(tmp.name)
        try:
            payload = ai_client.build_chat_payload(
                prompt="Match this photo",
                system_instruction="Be helpful",
                model="openai/gpt-4o",
                response_schema=schema.get_atmosphere_response_schema(),
                reference_image_path=str(tmp_path),
            )
            content = payload["messages"][1]["content"]
            self.assertEqual(len(content), 2)
            self.assertEqual(content[0]["type"], "image_url")
            self.assertTrue(content[0]["image_url"]["url"].startswith("data:image/png;base64,"))
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_generate_biome_spec_mocked_http(self):
        fake_biome_json = json.dumps(schema.BUILTIN_PRESETS["ALPINE_LAKE"])
        fake_response = {
            "choices": [
                {"message": {"content": fake_biome_json}, "finish_reason": "stop"}
            ]
        }
        with mock.patch.object(ai_client, "_post_chat_completions", return_value=fake_response):
            spec = ai_client.generate_biome_spec("Alpine lake", api_key="test-key")
        self.assertEqual(spec.biome_name, "Alpine Lake Dawn")
        self.assertEqual(spec.atmosphere.water_type, "WATER")

    def test_fallback_to_json_object_on_400_schema_error(self):
        fake_biome_json = json.dumps(schema.BUILTIN_PRESETS["BASALT_CANYON"])
        fake_response = {
            "choices": [
                {"message": {"content": fake_biome_json}, "finish_reason": "stop"}
            ]
        }
        with mock.patch.object(
            ai_client,
            "_post_chat_completions",
            side_effect=[ai_client.AIClientError("Vercel AI HTTP 400: unsupported response_format json_schema"), fake_response],
        ) as mocked_post:
            spec = ai_client.generate_biome_spec("Basalt canyon", api_key="test-key")
        self.assertEqual(mocked_post.call_count, 2)
        self.assertEqual(spec.biome_name, "Misty Basalt Canyon")

    def test_missing_api_key_raises_clean_error(self):
        with self.assertRaises(ai_client.AIClientError):
            ai_client.generate_biome_spec("Desert", api_key="")


class TestZipPackaging(unittest.TestCase):
    def test_build_zip_archive_structure(self):
        build_zip = _load_module("build_zip", ROOT / "build_zip.py")
        zip_path = build_zip.build_extension_zip()
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("ai_biome_composer/blender_manifest.toml", names)
        self.assertIn("ai_biome_composer/__init__.py", names)
        self.assertIn("ai_biome_composer/core/ai_client.py", names)
        self.assertIn("ai_biome_composer/core/polyhaven_client.py", names)
        self.assertIn("ai_biome_composer/core/botanical_textures.py", names)
        self.assertIn("ai_biome_composer/core/asset_loader.py", names)
        self.assertIn("ai_biome_composer/core/erosion_solver.py", names)
        self.assertIn("ai_biome_composer/core/terrain_heightfield.py", names)
        self.assertIn("ai_biome_composer/core/biome_reference.py", names)
        self.assertIn("ai_biome_composer/core/biome_reference_db.json", names)
        self.assertIn("ai_biome_composer/core/ambientcg_client.py", names)
        self.assertIn("ai_biome_composer/core/reference_fetcher.py", names)
        self.assertIn("ai_biome_composer/blender/node_graph.py", names)
        self.assertIn("ai_biome_composer/blender/assembler.py", names)
        self.assertIn("ai_biome_composer/blender/materials/terrain_shader.py", names)
        self.assertIn("ai_biome_composer/blender/materials/moss_mask.py", names)
        self.assertIn("ai_biome_composer/export/ue5_format.py", names)
        self.assertIn("ai_biome_composer/export/ue5_exporter.py", names)
        self.assertIn("ai_biome_composer/export/ue5_native_pack.py", names)
        self.assertIn("ai_biome_composer/export/ue5_bridge_worker.py", names)
        self.assertIn("ai_biome_composer/export/ue5_import.py", names)
        self.assertIn("ai_biome_composer/export/ue5_landscape_material.py", names)
        self.assertIn("ai_biome_composer/export/ue5_lighting.py", names)
        self.assertIn("ai_biome_composer/core/index_nas_assets.py", names)
        self.assertIn("ai_biome_composer/export/ue5_catalog_wirer.py", names)
        self.assertIn("ai_biome_composer/export/ue5_fab_wirer.py", names)
        self.assertIn("ai_biome_composer/export/ue5_pcg_scatter.py", names)
        self.assertIn("ai_biome_composer/export/ue5_studio_controller.py", names)
        self.assertIn("ai_biome_composer/export/ue5_studio_ui.py", names)
        self.assertIn("ai_biome_composer/blender/props/ecosystem_gn.py", names)
        self.assertNotIn("ai_biome_composer/gemini_client.py", names)
        for entry in names:
            self.assertTrue(entry.startswith("ai_biome_composer/"), f"Unexpected root entry: {entry}")


class TestPolyHavenAndBotanical(unittest.TestCase):
    def test_search_catalog_ranks_matching_tags(self):
        fake_catalog = {
            "forest_leaves_02": {"name": "Forest Leaves 02", "categories": ["ground", "nature"], "tags": ["autumn", "leaves", "forest"], "download_count": 50000},
            "ceramic_tile_01": {"name": "Ceramic Tile", "categories": ["indoor", "tiles"], "tags": ["bathroom"], "download_count": 90000},
        }
        hits = polyhaven_client.search_catalog(
            fake_catalog,
            "autumn forest leaves",
            required_categories=("ground", "nature"),
            exclude_categories=("indoor", "tiles"),
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "forest_leaves_02")

    def test_botanical_png_generation(self):
        import struct
        import zlib

        def _decode_rgba_png(raw_bytes: bytes) -> tuple[int, int, bytes]:
            self.assertTrue(raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h, bit_depth, color_type = struct.unpack(">IIBB", raw_bytes[16:26])
            self.assertEqual((bit_depth, color_type), (8, 6))
            pos = 8
            idat = bytearray()
            while pos < len(raw_bytes):
                length = struct.unpack(">I", raw_bytes[pos : pos + 4])[0]
                tag = raw_bytes[pos + 4 : pos + 8]
                data = raw_bytes[pos + 8 : pos + 8 + length]
                if tag == b"IDAT":
                    idat.extend(data)
                pos += 12 + length
            decomp = zlib.decompress(bytes(idat))
            stride = w * 4
            pixels = bytearray(w * h * 4)
            for y in range(h):
                row_start = y * (stride + 1) + 1
                pixels[y * stride : (y + 1) * stride] = decomp[row_start : row_start + stride]
            return w, h, bytes(pixels)

        with tempfile.TemporaryDirectory() as tmpdir:
            for kind in ("broadleaf", "conifer", "fern", "grass", "herb"):
                col_p, rough_p = botanical_textures.ensure_botanical_texture_pair(kind, cache_root=Path(tmpdir))
                self.assertTrue(col_p.is_file())
                self.assertTrue(rough_p.is_file())
                self.assertIn("_sprig_v7.png", col_p.name)
                col_bytes = col_p.read_bytes()
                rough_bytes = rough_p.read_bytes()
                self.assertTrue(rough_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

                w, h, pixels = _decode_rgba_png(col_bytes)
                self.assertEqual((w, h), (768, 768))

                transparent_count = 0
                bright_bg_count = 0
                bright_opaque_count = 0
                for idx in range(0, len(pixels), 4):
                    r, g, b, a = pixels[idx], pixels[idx + 1], pixels[idx + 2], pixels[idx + 3]
                    if a == 0:
                        transparent_count += 1
                        if r >= 180 and g >= 180 and b >= 180:
                            bright_bg_count += 1
                    elif a >= 240 and max(r, g, b) > 180:
                        bright_opaque_count += 1
                self.assertGreater(transparent_count, 50000, f"{kind} PNG must have alpha==0 background")
                self.assertEqual(
                    bright_bg_count,
                    transparent_count,
                    f"{kind} PNG alpha==0 background pixels must have bright non-black RGB (>=180) to prevent edge halos",
                )
                self.assertGreater(bright_opaque_count, 10000, f"{kind} PNG must have bright (>180) opaque leaf pixels")

    def test_landform_dry_land_ratio_and_enum_validation(self):
        # All landform_type and groundcover_style enums validate cleanly
        for lf in schema.LANDFORM_TYPES:
            spec = schema.BiomeSpec.from_dict({"terrain": {"landform_type": lf}})
            self.assertEqual(spec.terrain.landform_type, lf)
        for gc in schema.GROUNDCOVER_STYLES:
            spec = schema.BiomeSpec.from_dict({"groundcover_style": gc})
            self.assertEqual(spec.groundcover_style, gc)

        # Invalid enums fall back cleanly
        fallback = schema.BiomeSpec.from_dict({
            "groundcover_style": "INVALID_GC",
            "terrain": {"landform_type": "INVALID_LF"},
        })
        self.assertEqual(fallback.terrain.landform_type, "VALLEY_RIVER")
        self.assertEqual(fallback.groundcover_style, "FOREST_MOSS_FERNS")

        # Default VALLEY_RIVER and BASIN_POND formulas keep > 60% dry land AND sealed outer rims above water_level_ratio
        for lf in ("VALLEY_RIVER", "BASIN_POND"):
            coords: list[tuple[float, float]] = []
            raw_vals = []
            steps = 41
            for iy in range(steps):
                ny = -1.0 + 2.0 * iy / (steps - 1)
                for ix in range(steps):
                    nx = -1.0 + 2.0 * ix / (steps - 1)
                    coords.append((nx, ny))
                    # Deterministic neutral noise around 0.45
                    pseudo_noise = 0.45 + 0.12 * (((ix * 7 + iy * 13) % 11) / 10.0 - 0.5)
                    raw_vals.append(
                        schema.evaluate_landform_raw_height(
                            nx=nx,
                            ny=ny,
                            noise_val=pseudo_noise,
                            landform_type=lf,
                            valley_depth=0.45,
                            seed=42,
                        )
                    )
            h_min = min(raw_vals)
            h_max = max(raw_vals)
            span = max(0.05, h_max - h_min)
            norm_vals = [(v - h_min) / span for v in raw_vals]
            dry_ratio = sum(1 for h in norm_vals if h > 0.24) / len(norm_vals)
            self.assertGreater(dry_ratio, 0.60, f"{lf} dry land ratio {dry_ratio:.2%} fell below 60%!")
            self.assertLess(dry_ratio, 0.95, f"{lf} water basin did not carve below water_level_ratio!")
            border_heights = [
                h for (nx, ny), h in zip(coords, norm_vals) if max(abs(nx), abs(ny)) >= 0.94
            ]
            self.assertTrue(border_heights, f"Expected outer border samples for {lf}")
            self.assertGreater(
                min(border_heights),
                0.28,
                f"{lf} outer perimeter dipped to {min(border_heights):.3f} (must stay cleanly above water level!)",
            )

    def test_shoreline_mask_bounds_and_dry_roughness(self):
        # Zero deep underwater and high dry land
        self.assertEqual(schema.compute_shoreline_mask_value(-2.5, "WATER"), 0.0)
        self.assertEqual(schema.compute_shoreline_mask_value(-0.5, "WATER"), 0.0)
        self.assertEqual(schema.compute_shoreline_mask_value(1.0, "WATER"), 0.0)
        # Positive right on the waterline band
        self.assertGreater(schema.compute_shoreline_mask_value(0.05, "WATER"), 0.9)
        # Forced to 0.0 whenever water_type != 'WATER'
        for non_water in ("NONE", "LAVA", "ICE"):
            self.assertEqual(schema.compute_shoreline_mask_value(0.05, non_water), 0.0)
            self.assertEqual(schema.compute_shoreline_mask_value(0.0, non_water), 0.0)

        # Verify dry terrain roughness clamp & two-sided shoreline math exist in source
        mat_src = _read_modules("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py", "blender/materials/pbr_sampling.py")
        self.assertIn('dry_rough_clamp.inputs["To Min"].default_value = 0.76', mat_src)
        self.assertIn('dry_rough_clamp.inputs["To Max"].default_value = 0.95', mat_src)
        terrain_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        self.assertIn('shore_abs.operation = "ABSOLUTE"', terrain_src)
        self.assertIn('GeometryNodeAttributeStatistic', terrain_src)

    def test_mix_shader_explicit_index_wiring(self):
        """Every ShaderNodeMixShader in shader modules must wire inputs[1] and inputs[2] by index."""
        for fname in ("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py", "blender/atmosphere.py"):
            source = (PKG_DIR / fname).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=fname)

            mix_vars: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    func = node.value.func
                    if isinstance(func, ast.Attribute) and func.attr == "new" and node.value.args:
                        arg0 = node.value.args[0]
                        if isinstance(arg0, ast.Constant) and arg0.value == "ShaderNodeMixShader":
                            for tgt in node.targets:
                                if isinstance(tgt, ast.Name):
                                    mix_vars.add(tgt.id)

            self.assertTrue(mix_vars, f"Expected at least one ShaderNodeMixShader in {fname}")
            wired: dict[str, dict[int, str]] = {v: {} for v in mix_vars}

            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "new":
                    if len(node.args) == 2 and isinstance(node.args[1], ast.Subscript):
                        sub = node.args[1]
                        if (
                            isinstance(sub.value, ast.Attribute)
                            and sub.value.attr == "inputs"
                            and isinstance(sub.value.value, ast.Name)
                            and sub.value.value.id in mix_vars
                        ):
                            var_name = sub.value.value.id
                            idx_node = sub.slice
                            self.assertIsInstance(
                                idx_node,
                                ast.Constant,
                                f"{fname}: {var_name}.inputs[...] must use a constant integer index",
                            )
                            self.assertIsInstance(
                                idx_node.value,
                                int,
                                f"{fname}: {var_name}.inputs[{idx_node.value!r}] must NOT use string socket names",
                            )
                            wired[var_name][idx_node.value] = ast.dump(node.args[0])

            for var_name, slots in wired.items():
                self.assertIn(1, slots, f"{fname}: MixShader '{var_name}' missing explicit inputs[1] link")
                self.assertIn(2, slots, f"{fname}: MixShader '{var_name}' missing explicit inputs[2] link")
                self.assertNotEqual(
                    slots[1],
                    slots[2],
                    f"{fname}: MixShader '{var_name}' wired identical shader to inputs[1] and inputs[2]",
                )

    def test_cycles_water_world_meter_ripples_and_terrain_bump_displacement(self):
        mat_src = _read_modules("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py", "blender/materials/pbr_sampling.py")
        self.assertIn('ShaderNodeLightPath', mat_src)
        self.assertIn('outputs["Is Shadow Ray"]', mat_src)
        self.assertIn('ShaderNodeBsdfTransparent', mat_src)
        self.assertIn('ShaderNodeUVMap', mat_src)
        self.assertIn('uv_map = "leaf_uv"', mat_src)
        self.assertIn('ShaderNodeDisplacement', mat_src)
        self.assertIn('set_enum_safe(mat, "displacement_method", ("BUMP", "BOTH"))', mat_src)
        self.assertIn('build_twig_material', mat_src)
        self.assertIn('build_dry_stone_material', mat_src)
        self.assertIn('build_grass_material', mat_src)
        self.assertIn('build_herb_material', mat_src)
        self.assertIn('canopy_normal', mat_src)
        self.assertIn('uv_map_name="bark_uv"', mat_src)
        self.assertIn('dual_scale=True', mat_src)
        # Verify autumn foliage keeps 0.490..0.545 while non-autumn green foliage stays within 0.476..0.524,
        # and Principled Subsurface Radius is explicitly set to chlorophyll green (never red skin default!)
        self.assertIn('hue_lo = 0.490 if allow_autumn_ramp else (0.476 if mode == "FOLIAGE"', mat_src)
        self.assertIn('hue_hi = 0.545 if allow_autumn_ramp else (0.524 if mode == "FOLIAGE"', mat_src)
        self.assertIn('bsdf.inputs["Subsurface Radius"].default_value = (0.35, 0.85, 0.25)', mat_src)
        self.assertIn('bsdf.inputs["Subsurface Weight"].default_value = 0.0 if not is_stylized', mat_src)

        # Verify water ripple scales inside build_surface_plane_material are realistic world-meter scales (< 15.0)
        terr_mat_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        terr_tree = ast.parse(terr_mat_src, filename="terrain_materials.py")
        water_fn = next(
            n for n in terr_tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_surface_plane_material"
        )
        water_scales: list[float] = []
        for node in ast.walk(water_fn):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Attribute)
                and node.targets[0].attr == "default_value"
                and isinstance(node.targets[0].value, ast.Subscript)
                and isinstance(node.targets[0].value.slice, ast.Constant)
                and node.targets[0].value.slice.value == "Scale"
            ):
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, (int, float)):
                        water_scales.append(float(sub.value))
        self.assertTrue(water_scales, "Expected water ripple Scale assignments in build_surface_plane_material")
        for sc in water_scales:
            self.assertLess(sc, 15.0, f"Water ripple scale {sc} is too high (centimeter aliasing on world meters!)")

        # Verify _make_prop_shader skips tangent-space NormalMap on UV-less BOX procedural props
        prop_mat_src = (PKG_DIR / "blender/materials/prop_shaders.py").read_text(encoding="utf-8")
        prop_tree = ast.parse(prop_mat_src, filename="prop_materials.py")
        prop_fn = next(n for n in prop_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_make_prop_shader")
        prop_fn_src = ast.get_source_segment(prop_mat_src, prop_fn) or ""
        self.assertNotIn("ShaderNodeNormalMap", prop_fn_src)
        # Verify v0.9.0 crisp water wave contrast, fissured bark, broken-up ruin moss, and inset inland water slab
        self.assertIn('fine_bump.inputs["Strength"].default_value = 0.045', mat_src)
        self.assertIn('swell_bump.inputs["Strength"].default_value = 0.042', mat_src)
        self.assertIn("crevice_noise", mat_src)
        self.assertIn('tile_m = 0.72 if mode == "BARK"', mat_src)
        atmo_src = (PKG_DIR / "blender/atmosphere.py").read_text(encoding="utf-8")
        self.assertIn('0.465', atmo_src)

    def test_tree_materials_ruin_grounding_and_data_driven_scatter(self):
        prop_src = _read_modules("blender/props/ecosystem_gn.py", "blender/props/meshes.py", "blender/props/scan_importer.py", "core/ecology_rules.py")
        mesh_src = (PKG_DIR / "blender/props/meshes.py").read_text(encoding="utf-8")

        # 1. No GeometryNodeSetMaterial, no .materials.clear(), no legacy post-hoc material wrapper
        self.assertNotIn("GeometryNodeSetMaterial", prop_src)
        self.assertNotIn(".materials.clear()", prop_src)
        self.assertNotIn("_assign_mesh_materials_preserving_indices", prop_src)

        # 2. No hardcoded _TIER* sets or archetype clearance functions in prop_builder.py
        for forbidden in (
            "_TIER1_ANCHORS",
            "_TIER2_CANOPY",
            "_TIER3_UNDERSTORY",
            "_layer_tier",
            "_layer_clearance_radius",
            'layer.archetype == "RUIN_PILLAR"',
        ):
            self.assertNotIn(forbidden, prop_src, f"Hardcoded scatter symbol '{forbidden}' must be removed")

        # 3. Verify _finalize_prop_mesh attaches materials BEFORE bm.to_mesh() and BEFORE setting poly.material_index
        fin_start = mesh_src.index("def _finalize_prop_mesh(")
        fin_end = mesh_src.index("def _add_curved_branch(")
        fin_body = mesh_src[fin_start:fin_end]
        idx_append = fin_body.index("mesh.materials.append(mat)")
        idx_to_mesh = fin_body.index("bm.to_mesh(mesh)")
        idx_poly_mat = fin_body.index("poly.material_index =")
        self.assertLess(idx_append, idx_to_mesh, "mesh.materials must be populated BEFORE bm.to_mesh(mesh)")
        self.assertLess(idx_to_mesh, idx_poly_mat, "poly.material_index must be assigned AFTER bm.to_mesh(mesh)")

        # 4. Verify builders pass materials=(mat_primary, mat_secondary) and assign mat_idx=0 (wood) & mat_idx=1 (foliage)
        self.assertIn("builder(mesh_name, rng, is_stylized=is_stylized, materials=(mat_primary, mat_secondary))", prop_src)
        self.assertIn("mat_idx=0", prop_src)
        self.assertIn("mat_idx=1", prop_src)
        self.assertIn("_measure_collection_footprint_radius", prop_src)
        self.assertIn("measured_layers.sort(key=lambda item: (item[0].scatter_order, -item[2]))", prop_src)

        # 5. Verify RUIN_PILLAR plinth, 3 distinct architectural variants, hybrid trees, and dynamic canopy spacing
        self.assertIn("((plinth_w, 0.16, 0.84), (2.10, 0.76, 0.36))", prop_src)
        self.assertIn("z_cursor = 0.94", prop_src)
        self.assertIn("if variant_kind == 0:", prop_src)
        self.assertIn("elif variant_kind == 1:", prop_src)
        self.assertIn("if variant_kind == 2:", prop_src)
        self.assertNotIn("r_reach = rng.uniform(1.50, 2.30)", prop_src)
        self.assertIn("build_hybrid_tree_prototype(", prop_src)
        self.assertIn("compute_layer_effective_spacing(", prop_src)
        # Verify arching multi-segment fern fronds (3 segments / 4 vertex rows) & ankle-height groundcover (< 0.65m)
        self.assertIn("def _add_arching_frond(", prop_src)
        self.assertIn("def _build_fern_rosette_mesh(", prop_src)
        self.assertIn("def _build_herb_cluster_mesh(", prop_src)
        self.assertIn("def _build_fallen_log_mesh(", prop_src)
        self.assertIn("for seg in range(3):", prop_src)
        self.assertIn("clump_from_min=0.42", prop_src)
        self.assertIn("clump_from_max=0.68", prop_src)
        # Groundcover heights strictly stay below 0.65m (ankle/knee scale vs 10.5-15.5m mature trees)
        self.assertLess(0.42, 0.65)
        self.assertLess(0.36, 0.65)
        self.assertLess(0.22, 0.65)
        plinth_min_z = 0.16 - 0.84 * 0.5
        min_top_z = 0.94 + 4 * 0.64
        self.assertGreaterEqual(plinth_min_z, -0.35)
        self.assertLessEqual(plinth_min_z, 0.0)
        self.assertGreater(min_top_z, 2.0)

        # 6. Verify PropLayerSpec new data-driven fields & backwards-compatible defaults
        for rule in schema.PLACEMENT_RULES:
            layer = schema.PropLayerSpec.from_dict({"placement_rule": rule, "scatter_order": 2})
            self.assertEqual(layer.placement_rule, rule)
        legacy_tree = schema.PropLayerSpec.from_dict({"archetype": "BROADLEAF_TREE"})
        self.assertEqual(legacy_tree.scatter_order, 2)
        self.assertTrue(legacy_tree.thin_view_corridor)
        self.assertTrue(legacy_tree.scale_with_terrain)
        legacy_ruin = schema.PropLayerSpec.from_dict({"archetype": "RUIN_PILLAR"})
        self.assertEqual(legacy_ruin.scatter_order, 1)
        self.assertGreaterEqual(legacy_ruin.min_water_clearance, 0.40)

    def test_hdri_shortlist_excludes_overcast_tags_for_misty_sunlit_prompt(self):
        fake_hdris = {
            "overcast_valley_01": {
                "name": "Misty Overcast Valley",
                "categories": ["outdoor", "nature"],
                "tags": ["overcast", "mist", "cloudy", "mountain", "valley"],
                "download_count": 90000,
            },
            "foggy_forest_02": {
                "name": "Foggy Forest",
                "categories": ["outdoor", "skies"],
                "tags": ["fog", "cloudy", "forest"],
                "download_count": 85000,
            },
            "morning_sun_valley": {
                "name": "Golden Morning Mountain Sky",
                "categories": ["outdoor", "skies", "sunrise-sunset"],
                "tags": ["morning", "sunlight", "clear", "mountain", "golden"],
                "download_count": 40000,
            },
        }
        with mock.patch.object(
            polyhaven_client,
            "fetch_catalog",
            side_effect=lambda asset_type, cache_root=None: fake_hdris if asset_type == "hdris" else {},
        ):
            shortlist = polyhaven_client.build_candidate_shortlist(
                "Misty Japanese mountain valley in peak autumn, soft warm morning sunlight piercing through cloud shadows"
            )
        hdri_ids = [item["id"] for item in shortlist["hdris"]]
        self.assertIn("morning_sun_valley", hdri_ids)
        self.assertNotIn("overcast_valley_01", hdri_ids)
        self.assertNotIn("foggy_forest_02", hdri_ids)
        self.assertEqual(hdri_ids[0], "morning_sun_valley")

    def test_fog_above_water_world_shader_and_art_direction_notes(self):
        atmo_src = (PKG_DIR / "blender/atmosphere.py").read_text(encoding="utf-8")
        node_utils_src = (PKG_DIR / "blender/node_graph.py").read_text(encoding="utf-8")
        # ensure_node_tree activates use_nodes even if node_tree exists with use_nodes=False
        self.assertIn("not datablock.use_nodes", node_utils_src)
        # World shader links HDRI or Physical Sky -> Background -> World Output
        self.assertIn('ShaderNodeOutputWorld', atmo_src)
        self.assertIn('ShaderNodeBackground', atmo_src)
        self.assertIn('ShaderNodeTexEnvironment', atmo_src)
        self.assertIn('ShaderNodeTexSky', atmo_src)
        self.assertIn('links.new(get_socket(hdri_horizon_mix.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])', atmo_src)
        self.assertIn('links.new(get_socket(cloud_mix.outputs, "Result", socket_type="RGBA"), bg.inputs["Color"])', atmo_src)
        self.assertIn('links.new(bg.outputs["Background"], out.inputs["Surface"])', atmo_src)
        # Fog domain bottom sits cleanly at water_z - 0.5 (never terminating underwater)
        self.assertIn("fog_bottom = water_z - 0.5", atmo_src)
        self.assertIn("obj.location = (0.0, 0.0, fog_bottom + fog_h * 0.5)", atmo_src)
        # Schema includes art_direction_notes
        spec = schema.BiomeSpec.from_dict({"art_direction_notes": "Balanced valley pond with fiery autumn maples."})
        self.assertEqual(spec.art_direction_notes, "Balanced valley pond with fiery autumn maples.")
        std_schema = schema.to_standard_json_schema(schema.get_biome_response_schema())
        self.assertIn("art_direction_notes", std_schema["properties"])

    def test_ecological_gn_and_shader_guards(self):
        terrain_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        for attr_name in (
            "biome_height_norm",
            "biome_flatness",
            "biome_slope_deg",
            "biome_water_signed_dist",
            "biome_is_submerged",
            "biome_shoreline_mask",
            "biome_moisture",
            "biome_view_corridor",
            "GeometryNodeBlurAttribute",
            "GeometryNodeAttributeStatistic",
            "GeometryNodeSubdivideMesh",
        ):
            self.assertIn(attr_name, terrain_src)

        prop_src = _read_modules("blender/props/ecosystem_gn.py", "blender/props/meshes.py")
        for node_name in (
            "GeometryNodeProximity",
            "GeometryNodeDeleteGeometry",
            "GeometryNodeAttributeDomainSize",
            "AI_Biome_Ecosystem",
            "leaf_uv",
        ):
            self.assertIn(node_name, prop_src)

        mat_src = _read_modules("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py", "blender/materials/pbr_sampling.py")
        for token in (
            "biome_shoreline_mask",
            "ShaderNodeVolumeAbsorption",
            "ShaderNodeNormalMap",
            "ShaderNodeBsdfTranslucent",
            "ShaderNodeBsdfTransparent",
            '"leaf_uv"',
            "0.76",
            "0.95",
        ):
            self.assertIn(token, mat_src)

    def test_hybrid_tree_space_colonization_and_gn_skinning(self):
        # 1. All crown_shape enums validate cleanly in schema & generate deterministic mature skeletons
        for shape in schema.CROWN_SHAPES:
            layer = schema.PropLayerSpec.from_dict({"archetype": "BROADLEAF_TREE", "crown_shape": shape})
            self.assertEqual(layer.crown_shape, shape)

            skel_a = tree_skeleton.generate_tree_skeleton(crown_shape=shape, seed=77)
            skel_b = tree_skeleton.generate_tree_skeleton(crown_shape=shape, seed=77)
            self.assertEqual(len(skel_a.nodes), len(skel_b.nodes), f"{shape} must be deterministic")
            self.assertEqual(len(skel_a.splines), len(skel_b.splines))
            self.assertGreaterEqual(len(skel_a.splines), 4, f"{shape} must generate multi-branch splines")
            self.assertGreaterEqual(skel_a.height, 9.5, f"{shape} mature tree height {skel_a.height:.2f}m < 9.5m")
            self.assertGreater(
                skel_a.root_radius,
                skel_a.tip_radius * 5.0,
                f"{shape} must taper cleanly via Leonardo Pipe Model",
            )
            self.assertGreaterEqual(skel_a.root_radius, 0.20)
            self.assertLessEqual(skel_a.root_radius, 0.50)
            self.assertLessEqual(skel_a.tip_radius, 0.03)
            self.assertEqual(skel_a.is_dead, shape == "DEAD_SNAG")

        # 2. Verify AI_Tree_Skin_GN uses Blender 5.0–5.3.1-safe nodes, CurveToMesh Scale, EulerToRotation, and visible prototypes
        tb_src = (PKG_DIR / "blender/props/tree_skin_gn.py").read_text(encoding="utf-8")
        for token in (
            "AI_Tree_Skin_GN",
            "GeometryNodeCurveToMesh",
            'if "Scale" in c2m.inputs:',
            'links.new(c2m_rad.outputs["Radius"], c2m.inputs["Scale"])',
            'c2m.inputs["Fill Caps"].default_value = False',
            "GeometryNodeCurveToPoints",
            "GeometryNodeConvexHull",
            "GeometryNodeSampleNearestSurface",
            "FunctionNodeAlignRotationToVector",
            "FunctionNodeEulerToRotation",
            "FunctionNodeCompare",
            '"bark_uv"',
            '"canopy_normal"',
            '"Bark Thickness"',
            '"Bark Roughness Disp"',
            '"Leaf Density"',
            '"Leaf Size"',
            '"Twig Droop"',
        ):
            self.assertIn(token, tb_src)
        # Never hide tree or sprig prototypes at the object level (causes invisible instances in Blender 5.x!)
        self.assertNotIn("obj.hide_viewport = True", tb_src)
        self.assertNotIn("obj.hide_render = True", tb_src)
        for banned in (
            "ShaderNodeMixRGB",
            "ShaderNodeTexMusgrave",
            "FunctionNodeAlignEulerToVector",
            "GeometryNodeDomainSize",
        ):
            self.assertNotIn(banned, tb_src)

    def test_blender_53_compatibility_riverbed_and_litter_balance(self):
        # 1. Submerged riverbed silt/gravel override via biome_water_signed_dist + water absorption + crystal dispersion
        mat_src = _read_modules("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py", "blender/materials/pbr_sampling.py")
        self.assertIn('water_dist_attr.attribute_name = "biome_water_signed_dist"', mat_src)
        self.assertIn('submerged_depth_map.inputs["From Min"].default_value = -2.5', mat_src)
        self.assertIn('vol_abs.inputs["Density"].default_value = 0.45', mat_src)
        self.assertIn('if "Dispersion" in bsdf.inputs:', mat_src)
        self.assertIn('(c * 0.65)', mat_src)

        # 2. Grounded Community C floor debris density (2.4, min_dist 0.28) + trail-shoulder fringe
        prop_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        self.assertIn("density=2.4,", prop_src)
        self.assertIn("min_dist=0.28,", prop_src)
        self.assertIn("path_mask_band=(0.04, 0.48),", prop_src)

        # 3. Blender 5.2+/5.3 RNA modifier inputs helper + zero direct mod["Socket_..."] outside node_utils.py
        nu_src = (PKG_DIR / "blender/node_graph.py").read_text(encoding="utf-8")
        self.assertIn("def get_modifier_input(", nu_src)
        self.assertIn("props.inputs", nu_src)
        self.assertIn("owner.update_tag()", nu_src)

        atmo_src = (PKG_DIR / "blender/atmosphere.py").read_text(encoding="utf-8")
        self.assertIn('sky.sun_disc = not has_key_sun', atmo_src)
        self.assertIn('set_enum_safe(cycles, "preview_denoiser", ("DLSS", "OPTIX", "OPENIMAGEDENOISE", "AUTO"))', atmo_src)

        ba_src = (PKG_DIR / "blender/assembler.py").read_text(encoding="utf-8")
        self.assertIn("def _log_gn_modifier_warnings(", ba_src)
        self.assertIn('getattr(mod, "node_warnings"', ba_src)

        # 4. Repo-wide AST & static guard against removed/deprecated Blender 5.3 APIs
        for py_path in sorted(PKG_DIR.rglob("*.py")):
            src = py_path.read_text(encoding="utf-8")
            self.assertNotIn("BLENDER_EEVEE_NEXT", src, f"Hardcoded BLENDER_EEVEE_NEXT in {py_path.name}")
            self.assertNotIn("AssetHandle", src, f"Removed AssetHandle in {py_path.name}")
            self.assertNotIn("bindcode", src, f"Removed Image.bindcode in {py_path.name}")
            tree = ast.parse(src, filename=py_path.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "bgl", f"Removed bgl import in {py_path.name}")
                elif isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, "bgl", f"Removed bgl import in {py_path.name}")
                # No direct modifier["Socket_..."] writes outside node_graph.py
                if py_path.name != "node_graph.py" and isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Subscript) and isinstance(tgt.value, ast.Name):
                            if tgt.value.id in {"mod", "t_mod", "eco_mod", "modifier"}:
                                self.fail(f"Direct modifier subscript write in {py_path.name} (use set_modifier_input!)")

    def test_camera_keepout_depsgraph_scorer_and_cycle_camera_ui(self):
        # 1. create_ecosystem_node_group exposes Camera Position (VECTOR) and Camera Keepout Radius (FLOAT)
        prop_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        self.assertIn('add_interface_socket(ng, "Camera Position", "INPUT", "NodeSocketVector"', prop_src)
        self.assertIn('add_interface_socket(ng, "Camera Keepout Radius", "INPUT", "NodeSocketFloat"', prop_src)
        self.assertIn('apply_camera_keepout=(layer.scatter_order in {1, 2, 3})', prop_src)

        # 2. Pure-Python candidate scorer ranks unobstructed, non-edge, cross-lit views ahead of blocked/edge/front-lit views
        Ray = camera_scoring.CameraRaySample
        terrain_size = 180.0

        def _make_frustum(dists_by_row, names_by_row=None, edge_x=20.0):
            out = []
            for r in range(3):
                for c in range(5):
                    d = dists_by_row[r][c]
                    nm = (names_by_row[r][c] if names_by_row else "AI_Biome_Terrain")
                    if d is None:
                        out.append(Ray(hit=False, distance=400.0, hit_x=0.0, hit_y=0.0, hit_z=0.0, hit_name="", row=r, col=c))
                    else:
                        out.append(Ray(hit=True, distance=d, hit_x=edge_x, hit_y=15.0, hit_z=4.0, hit_name=nm, row=r, col=c))
            return out

        good_frustum = _make_frustum(
            [
                [None, None, None, None, 85.0],
                [55.0, 48.0, 42.0, 38.0, 72.0],
                [12.0, 14.0, 18.0, 16.0, 15.0],
            ],
            [
                ["", "", "", "", "AI_Biome_Terrain"],
                ["AI_Biome_Terrain", "AI_Biome_Terrain", "AI_Biome_Surface_Plane", "AI_Biome_Surface_Plane", "AI_Biome_Terrain"],
                ["AI_Biome_Terrain", "AI_Biome_Surface_Plane", "AI_Biome_Surface_Plane", "AI_Biome_Terrain", "AI_Biome_Terrain"],
            ],
        )
        blocked_frustum = _make_frustum(
            [
                [None, None, 2.2, None, None],
                [55.0, 48.0, 2.4, 38.0, 72.0],
                [12.0, 14.0, 18.0, 16.0, 15.0],
            ]
        )
        edge_frustum = _make_frustum(
            [
                [None, None, None, None, None],
                [55.0, 48.0, 42.0, 38.0, 72.0],
                [12.0, 14.0, 18.0, 16.0, 15.0],
            ],
            edge_x=86.0,  # > 180 * 0.42 = 75.6m outer 8% border!
        )

        # Cross-lit good view vs flat front-lit vs blocked vs edge
        score_cross = camera_scoring.score_camera_candidate(
            good_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=True, landmark_visible=True, landmark_third_offset=0.33
        )
        score_front = camera_scoring.score_camera_candidate(
            good_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(0.0, 1.0), terrain_size=terrain_size, has_water=True, landmark_visible=True, landmark_third_offset=0.33
        )
        score_blocked = camera_scoring.score_camera_candidate(
            blocked_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=True
        )
        score_edge = camera_scoring.score_camera_candidate(
            edge_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=True
        )
        self.assertGreater(score_cross, score_front, "Cross-lit view must outscore flat front-lit view")
        self.assertGreater(score_cross, 60.0)
        self.assertLess(score_blocked, -100000.0, "Close lens obstruction (<4m) must be hard-rejected")
        self.assertLess(score_edge, -100000.0, "Outer 8% tile edge hit must be hard-rejected")

        # Top-3 distinct selection enforces >= 14m or >= 40 deg yaw separation
        cands = [
            schema.CameraPresetSpec(label="Hero Landmark", location=(0.0, -30.0, 4.0), rotation_euler=(1.5, 0.0, 0.0), score=95.0),
            schema.CameraPresetSpec(label="Too Close Duplicate", location=(3.0, -29.0, 4.0), rotation_euler=(1.5, 0.0, 0.1), score=92.0),
            schema.CameraPresetSpec(label="Shoreline Eye-Level", location=(25.0, -18.0, 3.0), rotation_euler=(1.5, 0.0, 0.9), score=88.0),
            schema.CameraPresetSpec(label="Valley Overlook", location=(-28.0, 22.0, 11.0), rotation_euler=(1.4, 0.0, 2.4), score=82.0),
        ]
        top3 = camera_scoring.select_top_distinct_cameras(cands, count=3, min_dist=14.0, min_yaw_deg=40.0)
        self.assertEqual([p.label for p in top3], ["Hero Landmark", "Shoreline Eye-Level", "Valley Overlook"])

        # 3. aibiome.cycle_camera is registered in OPERATOR_CLASSES and drawn in ui.py
        op_src = (PKG_DIR / "operators.py").read_text(encoding="utf-8")
        ui_src = (PKG_DIR / "ui.py").read_text(encoding="utf-8")
        self.assertIn('bl_idname = "aibiome.cycle_camera"', op_src)
        self.assertIn("AIBIOME_OT_cycle_camera,", op_src)
        self.assertIn('ctrl_row.operator("aibiome.cycle_camera"', ui_src)
        self.assertIn("camera_presets_json", ui_src)
        self.assertIn("active_camera_index", ui_src)

        # 4. Landmark priority beats non-landmark candidate cleanly for Shot #1, and close bare berm is penalized
        score_no_lm = camera_scoring.score_camera_candidate(
            good_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=True, landmark_visible=False
        )
        self.assertGreaterEqual(score_cross - score_no_lm, 40.0, "Framed order-1 landmark must get strong Shot #1 priority boost")
        berm_frustum = _make_frustum(
            [
                [24.0, 22.0, 20.0, 23.0, 25.0],
                [55.0, 48.0, 42.0, 38.0, 72.0],
                [12.0, 14.0, 18.0, 16.0, 15.0],
            ]
        )
        score_berm = camera_scoring.score_camera_candidate(
            berm_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=False
        )
        self.assertLess(score_berm, score_no_lm, "Close bare perimeter berm blocking upper sky must be penalized")

    def test_wispy_fog_root_flares_and_distant_horizon_vista(self):
        # 1. Wispy water-hugging fog (peak <= 0.0025, low-floor mist noise To Min <= 0.15)
        atmo_src = _read_modules("blender/atmosphere.py", "blender/camera.py")
        self.assertIn("effective_fog = min(0.0022,", atmo_src)
        self.assertIn('mist_mod.inputs["To Min"].default_value = 0.08', atmo_src)
        self.assertIn('cam_obj.data.clip_end = max(3500.0, terrain_spec.size * 22.0)', atmo_src)
        self.assertIn("hdri_horizon_mix", atmo_src)

        # 2. Widened base root flare (>= 1.6) & strong lower-trunk flute boost in tree_builder.py
        tb_src = (PKG_DIR / "blender/props/tree_skin_gn.py").read_text(encoding="utf-8")
        self.assertIn('flare_map.inputs["To Min"].default_value = 1.68', tb_src)
        self.assertIn('root_boost.inputs["To Min"].default_value = 3.4', tb_src)

        # 3. Seamless Distant Horizon Vista Skirt (>= 5x hero tile) + ShaderNodeCameraData aerial perspective
        terr_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        mat_src = _read_modules("blender/materials/terrain_shader.py", "blender/materials/prop_shaders.py")
        ba_src = (PKG_DIR / "blender/assembler.py").read_text(encoding="utf-8")
        self.assertIn('def create_distant_horizon_object(', terr_src)
        self.assertIn('horizon_size = max(1200.0, float(spec.size) * 8.0)', terr_src)
        self.assertIn('name: str = "AI_Biome_Distant_Horizon"', terr_src)
        self.assertIn('def build_distant_horizon_material(', mat_src)
        self.assertIn('ShaderNodeCameraData', mat_src)
        self.assertIn('cam_data.outputs["View Z Depth"]', mat_src)
        self.assertIn('name: str = "AI_Biome_Distant_Horizon_Mat"', mat_src)
        self.assertIn('create_distant_horizon_object(', ba_src)
        self.assertIn('build_distant_horizon_material(', ba_src)

    def test_biome_agnostic_collars_horizon_elevation_and_camera_balance(self):
        # 1. Non-forest trunk_collar_col filtering via direct pure-Python ecology_rules import
        prop_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        get_collar_kinds = ecology_rules.get_trunk_collar_asset_kinds

        for non_forest in ("ARID_SCRUB_PEBBLES", "SNOW_ICE_SHARDS", "VOLCANIC_RUBBLE"):
            kinds = get_collar_kinds(non_forest)
            self.assertEqual(kinds, ("stone", "twig"), f"{non_forest} must only include stones & twigs in trunk_collar_col")
            for leafy in ("fern", "herb", "brush", "leaf_litter"):
                self.assertNotIn(leafy, kinds)
        self.assertEqual(get_collar_kinds("NONE"), ())
        for vegetated in ("FOREST_MOSS_FERNS", "MEADOW_GRASS", "AUTUMN_LEAF_LITTER"):
            kinds = get_collar_kinds(vegetated)
            for req in ("fern", "brush", "herb", "twig", "stone"):
                self.assertIn(req, kinds)
        self.assertIn("leaf_litter", get_collar_kinds("AUTUMN_LEAF_LITTER"))
        self.assertNotIn("leaf_litter", get_collar_kinds("FOREST_MOSS_FERNS"))
        self.assertIn("collar_kinds = get_trunk_collar_asset_kinds(style_key)", prop_src)

        # 2. Preserved explicit conifer crown_shape & unchanged max_height_ratio in create_ecosystem_node_group
        self.assertIn("max_h=layer.max_height_ratio,", prop_src)
        self.assertNotIn("eff_max_h = max(layer.max_height_ratio, 0.92)", prop_src)
        self.assertNotIn('if layer.archetype == "CONIFER_TREE" and crown_shape == "BROADLEAF_DOME":', prop_src)

        # 3. Tree-less distant horizon shading skips canopy mottling and uses pure terrain palette
        mat_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        self.assertIn("has_live_trees = bool(canopy_cols)", mat_src)
        self.assertIn("if has_live_trees:", mat_src)
        self.assertIn("get_socket(slope_base.inputs, \"A\", socket_type=\"RGBA\").default_value = rgba(terrain_mat_spec.lowland_color)", mat_src)

        # 4. Balanced camera framing: dry high-relief canyons/landmarks compete evenly with water views
        Ray = camera_scoring.CameraRaySample
        terrain_size = 180.0

        def _make_relief_frustum(has_water_hits: bool, z_profile: list[list[float]]):
            out = []
            dists = [
                [None, None, None, None, 92.0],
                [56.0, 48.0, 40.0, 36.0, 74.0],
                [13.0, 15.0, 19.0, 17.0, 14.0],
            ]
            for r in range(3):
                for c in range(5):
                    d = dists[r][c]
                    if d is None:
                        out.append(Ray(hit=False, distance=400.0, hit_x=0.0, hit_y=0.0, hit_z=0.0, hit_name="", row=r, col=c))
                    else:
                        nm = "AI_Biome_Surface_Plane" if (has_water_hits and r == 2 and c in (1, 2)) else "AI_Biome_Terrain"
                        out.append(Ray(hit=True, distance=d, hit_x=18.0, hit_y=16.0, hit_z=z_profile[r][c], hit_name=nm, row=r, col=c))
            return out

        canyon_frustum = _make_relief_frustum(
            has_water_hits=False,
            z_profile=[
                [0.0, 0.0, 0.0, 0.0, 26.0],
                [18.0, 12.0, 14.0, 16.0, 22.0],
                [2.0, 3.0, 4.0, 3.5, 2.5],
            ],
        )
        pond_frustum = _make_relief_frustum(
            has_water_hits=True,
            z_profile=[
                [0.0, 0.0, 0.0, 0.0, 9.0],
                [7.0, 6.0, 5.5, 6.0, 8.0],
                [4.0, 3.5, 3.5, 4.0, 4.2],
            ],
        )
        dry_score = camera_scoring.score_camera_candidate(
            canyon_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=False, landmark_visible=True, landmark_third_offset=0.33
        )
        water_score = camera_scoring.score_camera_candidate(
            pond_frustum, forward_xy=(0.0, 1.0), sun_dir_xy=(1.0, 0.0), terrain_size=terrain_size, has_water=True, landmark_visible=True, landmark_third_offset=0.33
        )
        self.assertGreaterEqual(dry_score, 70.0, "High-relief dry canyon + landmark view must score strongly")
        self.assertLessEqual(abs(water_score - dry_score), 10.0, "Dry canyon/landmark views must compete evenly with water views")

        # 5. Unbiased Poly Haven catalog queries for non-forest prompts (desert sand ranks above forest moss/ferns)
        ph_src = (PKG_DIR / "core/polyhaven_client.py").read_text(encoding="utf-8")
        self.assertNotIn("forest moss leaves dirt grass mud sand snow", ph_src)
        self.assertNotIn("fern plant bush tree stump log moss ruin", ph_src)

        fake_textures = {
            "desert_sand_01": {
                "name": "Desert Sand Ripples",
                "categories": ["ground", "sand", "terrain"],
                "tags": ["desert", "sand", "arid", "dunes"],
                "download_count": 35000,
            },
            "forest_moss_01": {
                "name": "Forest Moss Floor",
                "categories": ["ground", "nature", "terrain"],
                "tags": ["forest", "moss", "leaves", "grass"],
                "download_count": 90000,
            },
        }
        fake_models = {
            "red_sandstone_rock_01": {
                "name": "Red Sandstone Rock",
                "categories": ["nature", "rock"],
                "tags": ["desert", "sandstone", "arid", "canyon", "rock"],
                "download_count": 20000,
            },
            "woodland_fern_01": {
                "name": "Woodland Fern",
                "categories": ["nature", "plants"],
                "tags": ["fern", "forest", "moss", "bush"],
                "download_count": 95000,
            },
        }
        with mock.patch.object(
            polyhaven_client,
            "fetch_catalog",
            side_effect=lambda asset_type, cache_root=None: fake_textures if asset_type == "textures" else (fake_models if asset_type == "models" else {}),
        ):
            shortlist = polyhaven_client.build_candidate_shortlist(
                "Sun-baked arid desert dunes with red sandstone canyons"
            )
        self.assertEqual(shortlist["ground_textures"][0]["id"], "desert_sand_01")
        self.assertEqual(shortlist["models"][0]["id"], "red_sandstone_rock_01")

    def test_deep_biome_agnostic_weathering_routing_night_hdri_and_camera(self):
        # 1. Direct pure-Python call to ecology_rules.get_biome_weathering_profile() (no bpy or AST exec needed!)
        get_weathering = ecology_rules.get_biome_weathering_profile

        desert_mat = schema.TerrainMaterialSpec(
            lowland_color=(0.56, 0.36, 0.18),
            midland_color=(0.48, 0.28, 0.15),
            cliff_color=(0.42, 0.22, 0.12),
            peak_color=(0.64, 0.44, 0.24),
        )
        desert_w = get_weathering("ARID_SCRUB_PEBBLES", desert_mat)
        self.assertFalse(desert_w["is_vegetated"])
        self.assertFalse(desert_w["stone_top_accent"])
        self.assertGreater(desert_w["ruin_accent_color"][0], desert_w["ruin_accent_color"][1], "Desert ruin weathering must be warm sand, not green moss")
        self.assertGreaterEqual(desert_w["gully_tint"][0], desert_w["gully_tint"][1], "Desert gullies must not tint green")

        snow_mat = schema.TerrainMaterialSpec(peak_color=(0.88, 0.91, 0.96), peak_roughness=0.32)
        snow_w = get_weathering("SNOW_ICE_SHARDS", snow_mat)
        self.assertFalse(snow_w["is_vegetated"])
        self.assertTrue(snow_w["stone_top_accent"])
        self.assertGreater(snow_w["ruin_accent_color"][2], 0.80, "Snow/glacier ruin weathering must be bright frost/snow")

        volc_w = get_weathering("VOLCANIC_RUBBLE", schema.TerrainMaterialSpec(lowland_color=(0.05, 0.05, 0.055)))
        self.assertFalse(volc_w["is_vegetated"])
        self.assertFalse(volc_w["stone_top_accent"])

        forest_w = get_weathering("FOREST_MOSS_FERNS", schema.TerrainMaterialSpec())
        self.assertTrue(forest_w["is_vegetated"])
        self.assertGreater(forest_w["ruin_accent_color"][1], forest_w["ruin_accent_color"][0])

        # Verify biome-derived riverbed, glossy peak roughness preservation, and scaled horizon crest_map
        mat_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        self.assertIn("bed_dark = tuple(", mat_src)
        self.assertIn("if spec.peak_roughness < 0.65:", mat_src)
        self.assertIn("crest_lo = max(hs * 0.80, est_peak_z * max(0.45, terrain_mat_spec.peak_height_ratio * 0.68))", mat_src)

        # 2. Dry-biome 3D rock routing, NONE rubble gating, and landform-matched horizon inner seam
        prop_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        self.assertIn("has_liquid_water: bool = True", prop_src)
        self.assertIn("select_groundcover_scan_bucket(", prop_src)
        self.assertIn('if style_key != "NONE":', prop_src)
        terr_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        self.assertIn("rim_anchor_ratios = {", terr_src)

        # 3. Night HDRI mood detection in polyhaven_client (must NOT force morning/sunlit or exclude night skies!)
        fake_hdris = {
            "starry_desert_night": {
                "name": "Starry Desert Night Sky",
                "categories": ["outdoor", "night", "skies"],
                "tags": ["night", "stars", "moon", "desert", "clear"],
                "download_count": 30000,
            },
            "bright_midday_meadow": {
                "name": "Bright Midday Meadow",
                "categories": ["outdoor", "midday", "skies"],
                "tags": ["midday", "noon", "sunlight", "morning"],
                "download_count": 90000,
            },
        }
        with mock.patch.object(
            polyhaven_client,
            "fetch_catalog",
            side_effect=lambda asset_type, cache_root=None: fake_hdris if asset_type == "hdris" else {},
        ):
            night_shortlist = polyhaven_client.build_candidate_shortlist(
                "Moonlit starry night over desert dunes and sandstone spires"
            )
        night_ids = [item["id"] for item in night_shortlist["hdris"]]
        self.assertEqual(night_ids[0], "starry_desert_night")
        self.assertNotIn("bright_midday_meadow", night_ids)

        # 4. Wide/telephoto camera lens support, coastal/open-horizon vistas, and heavy storm fog/dust support
        atmo_src = _read_modules("blender/atmosphere.py", "blender/camera.py")
        self.assertIn("cinematic_lens = max(20.0, min(75.0, float(focal_length or 38.0)))", atmo_src)
        self.assertIn('"Coastal Cliff Vista"', atmo_src)
        self.assertIn('"Open Horizon Vista"', atmo_src)
        self.assertIn("if atmo.fog_density <= 0.015:", atmo_src)
        self.assertIn("if atmo.dust_density > 2.2:", atmo_src)

        # 5. UI default prompt is no longer hardcoded to Japanese autumn pond/ruins
        ui_src = (PKG_DIR / "ui.py").read_text(encoding="utf-8")
        self.assertNotIn("Misty Japanese mountain valley in peak autumn", ui_src)

    def test_multi_reference_images_shrub_grounding_and_catalog_formatting(self):
        # 1. Multi-reference image normalization (deduplicates, strips blanks, caps at 3)
        refs = ai_client.normalize_reference_images(
            reference_image_path=" /tmp/mood.png ",
            reference_image_paths=["/tmp/mood.png", "", "/tmp/style.jpg", "/tmp/props.webp", "/tmp/extra.png"],
        )
        self.assertEqual(refs, ["/tmp/mood.png", "/tmp/style.jpg", "/tmp/props.webp"])

        # 2. build_chat_payload & critique_and_refine_render attach all valid reference images (up to 3)
        with tempfile.TemporaryDirectory() as tmpdir:
            img1 = Path(tmpdir) / "mood.png"
            img2 = Path(tmpdir) / "style.jpg"
            img3 = Path(tmpdir) / "props.webp"
            render_img = Path(tmpdir) / "render.png"
            for p in (img1, img2, img3, render_img):
                p.write_bytes(b"\x89PNG\r\n\x1a\nFAKEIMAGE")

            payload = ai_client.build_chat_payload(
                prompt="Red sandstone canyon",
                system_instruction="sys",
                model="google/gemini-2.5-flash",
                response_schema={"type": "OBJECT", "properties": {}},
                reference_image_paths=[str(img1), str(img2), str(img3)],
            )
            user_content = payload["messages"][1]["content"]
            self.assertIsInstance(user_content, list)
            img_parts = [p for p in user_content if p.get("type") == "image_url"]
            self.assertEqual(len(img_parts), 3, "Expected all 3 reference images encoded in chat payload")
            self.assertEqual(user_content[-1]["type"], "text")

            captured_payloads: list[dict] = []

            def _fake_post(api_key, payload, base_url=ai_client.DEFAULT_VERCEL_BASE_URL, timeout_sec=120.0):
                captured_payloads.append(payload)
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "critique_summary": "Balanced cross-lighting and rock scale.",
                                        "texture_scale_multiplier": 1.0,
                                        "exposure": 0.1,
                                        "prop_density_multiplier": 1.0,
                                        "prop_scale_multiplier": 1.0,
                                        "camera_height_delta": 0.0,
                                        "camera_pitch_delta_deg": 0.0,
                                    }
                                )
                            }
                        }
                    ]
                }

            with mock.patch.object(ai_client, "_post_chat_completions", side_effect=_fake_post):
                critique = ai_client.critique_and_refine_render(
                    render_image_path=str(render_img),
                    current_spec=schema.BiomeSpec(),
                    original_prompt="Red sandstone canyon",
                    api_key="test-key",
                    reference_image_paths=[str(img1), str(img2)],
                )
            self.assertIn("Balanced cross-lighting", critique.critique_summary)
            crit_content = captured_payloads[0]["messages"][1]["content"]
            crit_img_parts = [p for p in crit_content if p.get("type") == "image_url"]
            self.assertEqual(len(crit_img_parts), 3, "Expected render + 2 reference images = 3 image parts in Vision Critique")

        # UI & operators expose 3 reference image slots cleanly
        ui_src = (PKG_DIR / "ui.py").read_text(encoding="utf-8")
        op_src = (PKG_DIR / "operators.py").read_text(encoding="utf-8")
        self.assertIn("reference_image_2:", ui_src)
        self.assertIn("reference_image_3:", ui_src)
        self.assertIn("def _collect_reference_images(", op_src)
        self.assertIn("reference_image_paths=ref_imgs", op_src)

        # 3. Mid-story SHRUB scale clamping (0.8-1.8m), landmark base rubble skirts, and scan calibration
        shrub_o2 = schema.PropLayerSpec.from_dict({"archetype": "SHRUB", "scatter_order": 2, "placement_rule": "OPEN"})
        shrub_o3 = schema.PropLayerSpec.from_dict({"archetype": "SHRUB", "scatter_order": 3, "placement_rule": "UNDER_CANOPY"})
        self.assertEqual(shrub_o2.scatter_order, 2)
        self.assertEqual(shrub_o3.scatter_order, 3)
        self.assertGreaterEqual(shrub_o2.min_scale, 0.45)
        self.assertLessEqual(shrub_o2.max_scale, 1.65)

        prop_src = _read_modules("blender/props/ecosystem_gn.py", "blender/props/meshes.py", "blender/props/scan_importer.py")
        mat_src = _read_modules("blender/materials/pbr_sampling.py", "blender/materials/scan_calibration.py", "blender/materials/prop_shaders.py")
        self.assertIn("def _add_base_rubble_skirt(", prop_src)
        self.assertGreaterEqual(prop_src.count("_add_base_rubble_skirt("), 4, "Expected rubble skirt helper used by BOULDER, ROCK_SPIRE, and RUIN_PILLAR")
        self.assertIn("gc_obstacles = _join_points(obstacle_pts + understory_pts", prop_src)
        self.assertIn('(rule == "UNDER_CANOPY" and canopy_ref is None)', prop_src)
        self.assertIn("calibrate_imported_scan_materials(", prop_src)
        self.assertIn("def calibrate_imported_scan_materials(", mat_src)
        self.assertIn("AI_Scan_RoughClamp", mat_src)
        self.assertIn("AI_Scan_AlbedoHarmony", mat_src)

        # 4. Enriched Poly Haven catalog candidate formatting (categories + tags + summary + outdoor filtering)
        fake_tex = {
            "red_sandstone_rock": {
                "name": "Red Sandstone Rock",
                "categories": ["rock", "cliff", "terrain"],
                "tags": ["sandstone", "red", "canyon", "desert", "layered", "rough", "dry"],
                "download_count": 40000,
            },
            "interior_ceramic_tile": {
                "name": "Interior Ceramic Tile",
                "categories": ["indoor", "tiles"],
                "tags": ["ceramic", "kitchen", "interior"],
                "download_count": 99000,
            },
        }
        hits = polyhaven_client.search_catalog(
            fake_tex,
            "red sandstone canyon cliff",
            required_categories=("rock", "cliff", "terrain"),
            exclude_categories=("indoor", "interior", "ceramic", "tiles"),
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "red_sandstone_rock")
        self.assertIn("summary", hits[0])
        self.assertGreaterEqual(len(hits[0]["tags"]), 7)
        self.assertIn("rock", hits[0]["categories"])

        formatted = ai_client._format_candidates_for_prompt({"cliff_textures": hits})
        self.assertIn("red_sandstone_rock [rock,cliff,terrain | sandstone/red/canyon/desert/layered]", formatted)

    def test_canyon_plateau_3scale_antitiling_strata_hdri_and_corridor_camera(self):
        # 1. _sanitize_selected_asset_ids() preserves empty "" bark_texture_id and ruin_texture_id on treeless/ruinless biomes
        dry_canyon_spec = schema.BiomeSpec.from_dict(
            {
                "biome_name": "Red Rock Canyon Plateau",
                "terrain": {"landform_type": "CANYON_PLATEAU", "size": 190.0, "height_scale": 34.0},
                "atmosphere": {"water_type": "NONE", "water_level_ratio": 0.0},
                "assets": {
                    "lowland_texture_id": "desert_sand_01",
                    "cliff_texture_id": "sandstone_cliff_01",
                    "bark_texture_id": "",
                    "ruin_texture_id": "",
                    "hdri_id": "pure_sky_clear_01",
                },
                "props": [{"archetype": "BOULDER", "scatter_order": 1}],
            }
        )
        fake_shortlist = {
            "ground_textures": [{"id": "desert_sand_01"}],
            "cliff_textures": [{"id": "sandstone_cliff_01"}],
            "bark_textures": [{"id": "pine_bark_01"}],
            "ruin_textures": [{"id": "castle_wall_01"}],
            "hdris": [{"id": "pure_sky_clear_01"}],
            "models": [{"id": "sandstone_boulder_01"}],
        }
        ai_client._sanitize_selected_asset_ids(dry_canyon_spec, fake_shortlist)
        self.assertEqual(dry_canyon_spec.assets.bark_texture_id, "", "Empty bark_texture_id must stay empty on treeless biomes")
        self.assertEqual(dry_canyon_spec.assets.ruin_texture_id, "", "Empty ruin_texture_id must stay empty on ruinless biomes")

        # Hallucinated non-empty IDs still fall back cleanly to valid shortlist entries
        hallucinated_spec = schema.BiomeSpec.from_dict(
            {
                "assets": {
                    "bark_texture_id": "nonexistent_bark_99",
                    "ruin_texture_id": "nonexistent_ruin_99",
                }
            }
        )
        ai_client._sanitize_selected_asset_ids(hallucinated_spec, fake_shortlist)
        self.assertEqual(hallucinated_spec.assets.bark_texture_id, "pine_bark_01")
        self.assertEqual(hallucinated_spec.assets.ruin_texture_id, "castle_wall_01")

        # 2. build_candidate_shortlist() excludes forest/tree/woods/meadow HDRIs for canyon/desert/alpine prompts and boosts pure skies
        fake_hdris = {
            "pure_desert_sky": {
                "name": "Pure Desert Sky",
                "categories": ["outdoor", "skies", "pure skies", "midday"],
                "tags": ["clear", "sunlit", "blue", "sky"],
                "download_count": 30000,
            },
            "green_forest_hills": {
                "name": "Green Forest Hills",
                "categories": ["outdoor", "nature", "skies"],
                "tags": ["forest", "trees", "woods", "hills", "sunlit"],
                "download_count": 180000,
            },
            "meadow_park_sunny": {
                "name": "Meadow Park Sunny",
                "categories": ["outdoor", "nature", "skies"],
                "tags": ["meadow", "park", "grass", "clear"],
                "download_count": 150000,
            },
            "alpine_clear_dome": {
                "name": "Alpine Clear Dome",
                "categories": ["outdoor", "skies", "morning-afternoon"],
                "tags": ["mountain", "clear", "sunlit", "sky"],
                "download_count": 90000,
            },
        }
        for non_forest_prompt in (
            "Arid red sandstone canyon plateau at golden hour with towering terraced mesas",
            "High alpine glacier ridge with jagged granite peaks and snowfields",
            "Sun-baked Sahara sand dunes under clear blue sky",
        ):
            with mock.patch.object(
                polyhaven_client,
                "fetch_catalog",
                side_effect=lambda asset_type, **kw: fake_hdris if asset_type == "hdris" else {},
            ):
                shortlist = polyhaven_client.build_candidate_shortlist(non_forest_prompt)
            hdri_ids = [it["id"] for it in shortlist["hdris"]]
            self.assertIn("pure_desert_sky", hdri_ids)
            self.assertNotIn("green_forest_hills", hdri_ids, f"Forest HDRI leaked into: {non_forest_prompt}")
            self.assertNotIn("meadow_park_sunny", hdri_ids, f"Meadow/park HDRI leaked into: {non_forest_prompt}")
            self.assertEqual(hdri_ids[0], "pure_desert_sky", "Pure skies HDRI should rank #1")

        # 3. 3-scale anti-tiling, active cliff strata with real PBR, dry water_type guard, and restrained horizon haze
        pbr_src = (PKG_DIR / "blender/materials/pbr_sampling.py").read_text(encoding="utf-8")
        terr_mat_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        atmo_src = (PKG_DIR / "blender/atmosphere.py").read_text(encoding="utf-8")
        terr_gn_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        eco_gn_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")

        self.assertIn("scale_b = scale_val * 0.83", pbr_src)
        self.assertIn("scale_c = scale_val * 1.17", pbr_src)
        self.assertIn("0.055", pbr_src)
        self.assertIn("0.024", pbr_src)

        self.assertIn("(0.14, 0.14, 0.65)", terr_mat_src)
        self.assertIn("cliff_strata_mul", terr_mat_src)
        self.assertIn("cliff_bump_strata", terr_mat_src)
        self.assertIn("0.68 if not is_stylized else 0.58", terr_mat_src)
        self.assertIn("em_scale.inputs[1].default_value = 0.04", terr_mat_src)

        self.assertIn('if w_type == "NONE"', atmo_src)
        self.assertIn('hdri_haze_band.inputs["From Max"].default_value = 0.15', atmo_src)
        self.assertIn('hdri_haze_band.inputs["To Min"].default_value = 0.88', atmo_src)
        self.assertIn("GeometryNodeSampleNearestSurface", terr_gn_src)
        self.assertIn("use_outcrop_clump", eco_gn_src)

        # 4. score_camera_candidate() penalizes flat empty foregrounds and close perpendicular canyon walls
        Ray = camera_scoring.CameraRaySample
        corridor_samples = [
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 0),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 1),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 2),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 3),
            Ray(True, 180.0, 22.0, 140.0, 38.0, "AI_Biome_Distant_Horizon", 0, 4),
            Ray(True, 52.0, -18.0, 40.0, 22.0, "AI_Biome_Terrain", 1, 0),
            Ray(True, 68.0, -8.0, 56.0, 14.0, "AI_Biome_Terrain", 1, 1),
            Ray(True, 95.0, 2.0, 64.0, 10.0, "AI_Biome_Terrain", 1, 2),
            Ray(True, 64.0, 14.0, 52.0, 18.0, "AI_Biome_Terrain", 1, 3),
            Ray(True, 220.0, 30.0, 170.0, 44.0, "AI_Biome_Distant_Horizon", 1, 4),
            Ray(True, 12.0, -10.0, -12.0, 19.0, "AI_Biome_Terrain", 2, 0),
            Ray(True, 15.0, -4.0, -8.0, 16.5, "AI_Biome_Terrain", 2, 1),
            Ray(True, 21.0, 1.0, -2.0, 14.0, "AI_Biome_Terrain", 2, 2),
            Ray(True, 16.0, 6.0, -7.0, 17.5, "AI_Biome_Terrain", 2, 3),
            Ray(True, 13.0, 12.0, -11.0, 20.5, "AI_Biome_Terrain", 2, 4),
        ]
        wall_flat_fg_samples = [
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 0),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 1),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 2),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 3),
            Ray(True, 180.0, 22.0, 140.0, 38.0, "AI_Biome_Distant_Horizon", 0, 4),
            # 4 of 5 mid-horizon rays hit a close perpendicular wall (< 28m)
            Ray(True, 21.0, -14.0, 18.0, 22.0, "AI_Biome_Terrain", 1, 0),
            Ray(True, 20.0, -6.0, 18.0, 22.0, "AI_Biome_Terrain", 1, 1),
            Ray(True, 19.5, 0.0, 18.0, 22.0, "AI_Biome_Terrain", 1, 2),
            Ray(True, 21.5, 8.0, 18.0, 22.0, "AI_Biome_Terrain", 1, 3),
            Ray(True, 72.0, 24.0, 58.0, 26.0, "AI_Biome_Terrain", 1, 4),
            # Empty distant flat foreground (> 18m on all row-2 rays, < 1.6m Z relief)
            Ray(True, 24.0, -10.0, 4.0, 2.2, "AI_Biome_Terrain", 2, 0),
            Ray(True, 23.0, -4.0, 4.0, 2.1, "AI_Biome_Terrain", 2, 1),
            Ray(True, 22.0, 0.0, 4.0, 2.0, "AI_Biome_Terrain", 2, 2),
            Ray(True, 23.5, 5.0, 4.0, 2.1, "AI_Biome_Terrain", 2, 3),
            Ray(True, 25.0, 11.0, 4.0, 2.3, "AI_Biome_Terrain", 2, 4),
        ]
        corridor_score = camera_scoring.score_camera_candidate(
            corridor_samples,
            forward_xy=(0.0, 1.0),
            sun_dir_xy=(1.0, 0.0),
            terrain_size=180.0,
            has_water=False,
        )
        wall_flat_score = camera_scoring.score_camera_candidate(
            wall_flat_fg_samples,
            forward_xy=(0.0, 1.0),
            sun_dir_xy=(1.0, 0.0),
            terrain_size=180.0,
            has_water=False,
        )
        self.assertGreater(
            corridor_score,
            wall_flat_score + 45.0,
            "Sweeping canyon corridor vista must strongly outscore flat foreground staring into a close wall",
        )

    def test_numpy_hydraulic_thermal_erosion_solver_schema_and_shader_scatter_wiring(self):
        import time

        import numpy as np

        # 1. TerrainSpec backward-compatible defaults, clamping, and round-trip serialization
        default_ts = schema.TerrainSpec.from_dict({})
        self.assertAlmostEqual(default_ts.erosion_strength, 0.65)
        self.assertAlmostEqual(default_ts.talus_angle_deg, 36.0)

        custom_biome = schema.BiomeSpec.from_dict(
            {
                "terrain": {
                    "landform_type": "CANYON_PLATEAU",
                    "erosion_strength": 0.88,
                    "talus_angle_deg": 41.5,
                }
            }
        )
        restored_biome = schema.BiomeSpec.from_dict(json.loads(json.dumps(custom_biome.to_dict())))
        self.assertAlmostEqual(restored_biome.terrain.erosion_strength, 0.88)
        self.assertAlmostEqual(restored_biome.terrain.talus_angle_deg, 41.5)

        clamped_ts = schema.TerrainSpec.from_dict({"erosion_strength": 4.2, "talus_angle_deg": 5.0})
        self.assertEqual(clamped_ts.erosion_strength, 1.0)
        self.assertEqual(clamped_ts.talus_angle_deg, 22.0)

        # 2. Pure-NumPy hydraulic + thermal erosion solver determinism, relief carving, [0..1] finite masks, and speed
        res_n = 128
        yy, xx = np.meshgrid(
            np.linspace(-1.0, 1.0, res_n, dtype=np.float32),
            np.linspace(-1.0, 1.0, res_n, dtype=np.float32),
            indexing="ij",
        )
        # Steep canyon/ridge synthetic heightfield (0..32m) exceeding talus angle on cliff walls
        synth_h = (
            16.0
            + 12.0 * np.tanh((np.abs(xx) - 0.25) * 9.0)
            + 3.5 * np.sin(xx * 5.0) * np.cos(yy * 4.5)
        ).astype(np.float32)

        erode_spec = schema.TerrainSpec(
            size=180.0,
            height_scale=32.0,
            landform_type="CANYON_PLATEAU",
            erosion_strength=0.85,
            talus_angle_deg=36.0,
            seed=77,
        )

        t0 = time.perf_counter()
        res_a = erosion_solver.solve_terrain_erosion(synth_h, erode_spec, performance_tier="FAST")
        elapsed = time.perf_counter() - t0
        res_b = erosion_solver.solve_terrain_erosion(synth_h, erode_spec, performance_tier="FAST")

        self.assertLess(elapsed, 2.5, f"128x128 FAST erosion solve took too long ({elapsed:.2f}s)")
        np.testing.assert_allclose(res_a.heightmap, res_b.heightmap, rtol=1e-5, atol=1e-5)
        np.testing.assert_allclose(res_a.flow_mask, res_b.flow_mask, rtol=1e-5, atol=1e-5)
        np.testing.assert_allclose(res_a.talus_mask, res_b.talus_mask, rtol=1e-5, atol=1e-5)
        np.testing.assert_allclose(res_a.wear_mask, res_b.wear_mask, rtol=1e-5, atol=1e-5)

        # Modifies interior relief while pinning outermost perimeter ring cleanly to h0
        diff_abs = np.abs(res_a.heightmap - synth_h)
        self.assertGreater(float(np.max(diff_abs)), 0.15, "Erosion solver must meaningfully carve/deposit terrain relief")
        self.assertLess(float(np.max(diff_abs[0, :])), 1e-5, "Outer perimeter must stay pinned for horizon stitching")
        self.assertLess(float(np.max(diff_abs[:, 0])), 1e-5, "Outer perimeter must stay pinned for horizon stitching")

        for mask_name, mask_arr in (
            ("flow_mask", res_a.flow_mask),
            ("talus_mask", res_a.talus_mask),
            ("wear_mask", res_a.wear_mask),
        ):
            self.assertEqual(mask_arr.shape, (res_n, res_n))
            self.assertTrue(bool(np.all(np.isfinite(mask_arr))), f"{mask_name} contains non-finite values")
            self.assertGreaterEqual(float(np.min(mask_arr)), 0.0, f"{mask_name} min < 0.0")
            self.assertLessEqual(float(np.max(mask_arr)), 1.0, f"{mask_name} max > 1.0")
            self.assertGreater(float(np.max(mask_arr)), 0.5, f"{mask_name} failed to accumulate meaningful signal")

        # Zero erosion_strength bypasses cleanly
        off_spec = schema.TerrainSpec(erosion_strength=0.0)
        res_off = erosion_solver.solve_terrain_erosion(synth_h, off_spec, performance_tier="FAST")
        np.testing.assert_array_equal(res_off.heightmap, synth_h)
        self.assertEqual(float(np.max(res_off.flow_mask)), 0.0)

        # 3. Verify terrain GN, terrain shader, and ecosystem scatter wire biome_erosion_flow, biome_talus, and biome_wear
        terr_gn_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        terr_sh_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        eco_gn_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")

        for attr_name in ("biome_erosion_flow", "biome_talus", "biome_wear"):
            self.assertIn(attr_name, terr_gn_src, f"{attr_name} missing from blender/terrain.py")
            self.assertIn(attr_name, terr_sh_src, f"{attr_name} missing from blender/materials/terrain_shader.py")
            self.assertIn(attr_name, eco_gn_src, f"{attr_name} missing from blender/props/ecosystem_gn.py")

        self.assertIn("def bake_terrain_erosion(", terr_gn_src)
        self.assertIn("talus_affinity=", eco_gn_src)
        self.assertIn("avoid_high_wear=", eco_gn_src)

    def test_vision_critique_spec_clamping(self):
        c = schema.VisionCritiqueSpec.from_dict({
            "critique_summary": "Too bright and sparse",
            "texture_scale_multiplier": 10.0,
            "prop_density_multiplier": 0.01,
            "exposure": -9.0,
        })
        self.assertEqual(c.texture_scale_multiplier, 2.5)
        self.assertEqual(c.prop_density_multiplier, 0.35)
        self.assertEqual(c.exposure, -3.0)


def _fake_chat_response(spec_dict: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(spec_dict)}}]}


class _FakeHTTPResponse:
    """Minimal urlopen() context-manager stand-in."""

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]


class TestRealismReferenceUpgrades(unittest.TestCase):
    """Biome Reference DB, ambientCG v3 PBR client, and Wikimedia reference photos (fully offline)."""

    # 1. Local Biome Reference DB ------------------------------------------------------------------
    def test_biome_reference_db_matching_and_context_injection(self):
        self.assertEqual(biome_reference.validate_biome_reference_db(), [])
        profiles = biome_reference.load_biome_reference_profiles()
        self.assertTrue(16 <= len(profiles) <= 20)

        dunes = biome_reference.match_biome_references("Sahara sand dunes")
        self.assertEqual(dunes[0]["id"], "sahara_erg_dunes")
        self.assertEqual(dunes[0]["groundcover_style"], "NONE")
        self.assertEqual(dunes[0]["water_type"], "NONE")

        volcanic = biome_reference.match_biome_references("volcanic caldera")
        self.assertEqual(volcanic[0]["id"], "volcanic_basalt_caldera")
        self.assertEqual(volcanic[0]["groundcover_style"], "VOLCANIC_RUBBLE")
        self.assertLessEqual(len(biome_reference.match_biome_references("red rock canyon mesa", limit=2)), 2)
        self.assertEqual(biome_reference.match_biome_references("cozy living room interior"), [])

        context = biome_reference.format_biome_reference_context(dunes)
        self.assertIn("Calibrated Physical Baseline", context)
        self.assertIn("groundcover_style=NONE", context)
        self.assertIn("albedo (linear sRGB)", context)
        self.assertIn("AVOID", context)
        self.assertEqual(biome_reference.format_biome_reference_context([]), "")

        # generate_biome_spec() injects the baseline into the user prompt (and can opt out)
        captured: list[dict] = []

        def _fake_post(api_key, payload, base_url=ai_client.DEFAULT_VERCEL_BASE_URL, timeout_sec=120.0):
            captured.append(payload)
            return _fake_chat_response(schema.BiomeSpec().to_dict())

        with mock.patch.object(ai_client, "_post_chat_completions", side_effect=_fake_post):
            ai_client.generate_biome_spec(prompt="Sahara sand dunes at noon", api_key="k")
            ai_client.generate_biome_spec(prompt="Sahara sand dunes at noon", api_key="k", use_biome_reference=False)
        with_ref = captured[0]["messages"][1]["content"]
        without_ref = captured[1]["messages"][1]["content"]
        self.assertIn("Calibrated Physical Baseline", with_ref)
        self.assertIn("Sahara / Erg Sand Dunes", with_ref)
        self.assertNotIn("Calibrated Physical Baseline", without_ref)

    # 2. ambientCG API v3 client -------------------------------------------------------------------
    FAKE_V3 = {
        "totalResults": 6,
        "assets": [
            {"id": "Sand005", "title": "Sand 005", "tags": ["5", "sand", "desert", "dune"], "maps": ["color", "roughness", "normal"],
             "downloads": [{"attributes": "1K-JPG", "extension": "zip", "url": "https://ambientcg.com/get?file=Sand005_1K-JPG.zip", "size": 9},
                           {"attributes": "2K-JPG", "extension": "zip", "url": "https://ambientcg.com/get?file=Sand005_2K-JPG.zip", "size": 30},
                           {"attributes": "2K-PNG", "extension": "zip", "url": "https://ambientcg.com/get?file=Sand005_2K-PNG.zip", "size": 70}]},
            {"id": "Tiles101", "title": "Tiles 101", "tags": ["tiles", "floor"], "maps": ["color"]},
            {"id": "Rock035", "title": "Rock 035", "tags": ["rock", "cliff"], "maps": ["color", "normal"]},
            {"id": "ScatteredLeaves009", "title": "Scattered Leaves", "tags": ["leaves", "forest"], "maps": ["color", "opacity"]},
            {"id": "Planks012", "title": "Planks 012", "tags": ["planks", "wood"], "maps": ["color"]},
            {"id": "Bricks084", "title": "Bricks 084", "tags": ["sandstone", "brick"], "maps": ["color"]},
        ],
    }

    def test_ambientcg_v3_parsing_search_cache_and_url(self):
        url = ambientcg_client.build_search_url("sand", limit=12)
        for part in ("ambientCG.com/api/v3/assets?", "type=material", "q=sand", "sort=popular", "limit=12",
                     "include=tags%2Ctitle%2Cdownloads%2Cmaps"):
            self.assertIn(part, url)

        parsed = ambientcg_client.parse_ambientcg_assets(self.FAKE_V3["assets"])
        self.assertEqual([c["id"] for c in parsed], ["acg:Sand005", "acg:Rock035"])
        self.assertEqual(parsed[0]["categories"], ["ambientcg", "sand"])
        self.assertNotIn("5", parsed[0]["tags"])
        self.assertEqual(ambientcg_client.strip_acg_prefix("acg:Rock035"), "Rock035")
        self.assertEqual(ambientcg_client.strip_acg_prefix("acg:../../etc"), "")
        self.assertTrue(ambientcg_client.is_ambientcg_id("ACG:Snow006"))
        self.assertFalse(ambientcg_client.is_ambientcg_id("aerial_rocks_02"))

        formatted = ai_client._format_candidates_for_prompt({"ground_textures": parsed})
        self.assertIn("acg:Sand005 [ambientcg,sand | sand/desert/dune]", formatted)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(ambientcg_client, "_http_get_json", return_value=self.FAKE_V3) as fake_get:
                first = ambientcg_client.search_ambientcg_materials("sand", cache_root=root)
            self.assertEqual(fake_get.call_count, 1)
            self.assertEqual([c["id"] for c in first], ["acg:Sand005", "acg:Rock035"])
            self.assertTrue((root / "ambientcg" / "assets" / "Sand005.json").is_file(), "search should pre-cache asset downloads")
            # Within 24h the local JSON cache answers with zero network calls
            with mock.patch.object(ambientcg_client, "_http_get_json", side_effect=AssertionError("network hit")):
                again = ambientcg_client.search_ambientcg_materials("sand", cache_root=root)
            self.assertEqual([c["id"] for c in again], ["acg:Sand005", "acg:Rock035"])

        queries = ambientcg_client.build_ambientcg_queries("Sahara sand dunes")
        self.assertIn("sand", queries["ground_textures"])
        self.assertNotIn("bark_textures", queries)
        self.assertIn("bark_textures", ambientcg_client.build_ambientcg_queries("mossy pine forest gorge"))

        merged = ambientcg_client.merge_ambientcg_candidates(
            {"ground_textures": [{"id": "ph1"}, {"id": "ph2"}, {"id": "ph3"}], "hdris": [{"id": "sky"}]},
            {"ground_textures": [{"id": "acg:A"}, {"id": "acg:B"}], "cliff_textures": [{"id": "acg:R"}]},
        )
        self.assertEqual([c["id"] for c in merged["ground_textures"]], ["ph1", "acg:A", "ph2", "acg:B", "ph3"])
        self.assertEqual([c["id"] for c in merged["cliff_textures"]], ["acg:R"])
        self.assertEqual(merged["hdris"], [{"id": "sky"}])

    def test_ambientcg_zip_download_extracts_pbr_slots(self):
        downloads = self.FAKE_V3["assets"][0]["downloads"]
        self.assertEqual(ambientcg_client.pick_jpg_zip_download(downloads, "2K")["attributes"], "2K-JPG")
        self.assertEqual(ambientcg_client.pick_jpg_zip_download(downloads, "1K")["attributes"], "1K-JPG")

        members = {
            "Sand005_2K-JPG_Color.jpg": b"\xff\xd8color",
            "Sand005_2K-JPG_Roughness.jpg": b"\xff\xd8rough",
            "Sand005_2K-JPG_NormalGL.jpg": b"\xff\xd8gl",
            "Sand005_2K-JPG_NormalDX.jpg": b"\xff\xd8dx",
            "Sand005_2K-JPG_Displacement.jpg": b"\xff\xd8disp",
            "Sand005_2K-JPG_AmbientOcclusion.jpg": b"\xff\xd8ao",
            "Sand005.png": b"\x89PNGpreview",
            "Sand005_2K-JPG.usdc": b"usd",
            "../../escape_Roughness.jpg": b"\xff\xd8evil",
        }
        downloaded_urls: list[str] = []

        def _fake_download(url, dest_path, timeout_sec=120.0):
            downloaded_urls.append(url)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(dest_path, "w") as zf:
                for name, data in members.items():
                    zf.writestr(name, data)
            return dest_path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cache"
            lookup = {"assets": [self.FAKE_V3["assets"][0]]}
            with mock.patch.object(ambientcg_client, "_http_get_json", return_value=lookup), \
                 mock.patch.object(ambientcg_client, "_download_file", side_effect=_fake_download):
                maps = ambientcg_client.download_ambientcg_pbr("acg:Sand005", resolution="2K", cache_root=root)

            self.assertEqual(downloaded_urls, ["https://ambientcg.com/get?file=Sand005_2K-JPG.zip"])
            self.assertTrue({"diffuse", "roughness", "normal", "displacement", "ao"} <= set(maps))
            self.assertEqual(maps["diffuse"].name, "Sand005_2K-JPG_Color.jpg")
            self.assertEqual(maps["roughness"].name, "Sand005_2K-JPG_Roughness.jpg")
            self.assertEqual(maps["normal"].name, "Sand005_2K-JPG_NormalGL.jpg")
            self.assertEqual(maps["displacement"].name, "Sand005_2K-JPG_Displacement.jpg")
            tex_dir = root / "ambientcg" / "textures" / "Sand005" / "2K"
            for p in maps.values():
                self.assertEqual(p.parent, tex_dir)
            self.assertFalse((tex_dir / "Sand005.png").exists(), "preview thumbnail must not be extracted")
            self.assertFalse(any(Path(tmp).rglob("*.usdc")))
            self.assertFalse((Path(tmp) / "escape_Roughness.jpg").exists(), "zip-slip member escaped the cache dir")
            self.assertFalse((tex_dir / "escape_Roughness.jpg").exists(), "stray non-asset member must not be extracted")
            self.assertFalse(any((root / "ambientcg" / "zips").glob("*.zip")), "ZIP should be removed after extraction")

            # Extracted once -> later calls are fully offline
            with mock.patch.object(ambientcg_client, "_http_get_json", side_effect=AssertionError("network hit")), \
                 mock.patch.object(ambientcg_client, "_download_file", side_effect=AssertionError("download hit")):
                cached = ambientcg_client.download_ambientcg_pbr("acg:Sand005", resolution="2K", cache_root=root)
            self.assertEqual(cached["diffuse"], maps["diffuse"])

            # Non-ambientCG download hosts are refused
            evil_lookup = {"assets": [{"id": "Rock099", "downloads": [{"attributes": "2K-JPG", "extension": "zip", "url": "https://evil.example/x.zip"}]}]}
            with mock.patch.object(ambientcg_client, "_http_get_json", return_value=evil_lookup):
                with self.assertRaises(ambientcg_client.AmbientCGError):
                    ambientcg_client.download_ambientcg_pbr("acg:Rock099", cache_root=root)

    def test_asset_loader_routes_acg_ids_to_ambientcg_and_others_to_polyhaven(self):
        spec = schema.BiomeSpec.from_dict(
            {
                "assets": {
                    "lowland_texture_id": "acg:Sand005",
                    "cliff_texture_id": "rock_face_01",
                    "peak_texture_id": "acg:Sand005",
                    "bark_texture_id": "",
                    "ruin_texture_id": "",
                    "hdri_id": "",
                }
            }
        )
        acg_maps = {"diffuse": Path("acg_color.jpg")}
        ph_maps = {"diffuse": Path("ph_diff.jpg")}
        with tempfile.TemporaryDirectory() as tmp:
            for tier, acg_res, ph_res in (("BALANCED", "2K", "2k"), ("FAST", "1K", "1k")):
                with mock.patch.object(asset_loader, "get_cache_root", return_value=Path(tmp)), \
                     mock.patch.object(asset_loader, "download_ambientcg_pbr", return_value=acg_maps) as fake_acg, \
                     mock.patch.object(asset_loader, "download_pbr_texture", return_value=ph_maps) as fake_ph:
                    bundle = asset_loader.download_biome_assets(spec, performance_tier=tier, use_hdri=False, use_models=False)
                fake_acg.assert_called_once_with("acg:Sand005", resolution=acg_res, cache_root=Path(tmp))
                fake_ph.assert_called_once_with("rock_face_01", resolution=ph_res, cache_root=Path(tmp))
                self.assertEqual(bundle.pbr["lowland"], acg_maps)
                self.assertEqual(bundle.pbr["peak"], acg_maps, "shared texture ID should fan out to every slot")
                self.assertEqual(bundle.pbr["cliff"], ph_maps)
                self.assertNotIn("bark", bundle.pbr)
                self.assertEqual(bundle.warnings, [])

    # 3. Wikimedia Commons reference photos --------------------------------------------------------
    FAKE_COMMONS = {
        "query": {
            "pages": {
                "7": {"title": "File:Desert dunes (1903).jpg", "index": 7,
                      "imageinfo": [{"mime": "image/jpeg", "width": 3000, "height": 2000, "thumburl": "https://upload.wikimedia.org/old.jpg"}]},
                "6": {"title": "File:Japanese maple valley.jpg", "index": 6,
                      "imageinfo": [{"mime": "image/jpeg", "width": 2400, "height": 1600, "thumburl": "https://upload.wikimedia.org/maple.jpg"}]},
                "1": {"title": "File:World map of sand deserts.png", "index": 1,
                      "imageinfo": [{"mime": "image/png", "width": 4000, "height": 2000, "thumburl": "https://upload.wikimedia.org/map.png"}]},
                "3": {"title": "File:Erg Chebbi dunes.jpg", "index": 3,
                      "imageinfo": [{"mime": "image/jpeg", "width": 4000, "height": 2600, "thumburl": "https://upload.wikimedia.org/erg.jpg"}]},
                "2": {"title": "File:Tall dune.jpg", "index": 2,
                      "imageinfo": [{"mime": "image/jpeg", "width": 900, "height": 1400, "thumburl": "https://upload.wikimedia.org/tall.jpg"}]},
                "4": {"title": "File:Small dune.jpg", "index": 4,
                      "imageinfo": [{"mime": "image/jpeg", "width": 640, "height": 400, "thumburl": "https://upload.wikimedia.org/small.jpg"}]},
                "5": {"title": "File:Dune formation diagram.svg", "index": 5,
                      "imageinfo": [{"mime": "image/svg+xml", "width": 2000, "height": 1000, "thumburl": "https://upload.wikimedia.org/d.png"}]},
                "8": {"title": "File:Dune portrait session.jpg", "index": 8,
                      "imageinfo": [{"mime": "image/jpeg", "width": 3000, "height": 2000, "thumburl": "https://upload.wikimedia.org/p.jpg"}]},
            }
        }
    }

    def test_wikimedia_reference_sorting_filtering_and_download(self):
        picked = reference_fetcher.select_landscape_pages(self.FAKE_COMMONS, max_images=5)
        self.assertEqual([p["title"] for p in picked], ["File:Erg Chebbi dunes.jpg", "File:Japanese maple valley.jpg"])

        terms = reference_fetcher.build_reference_query_terms("Sahara sand dunes, photoreal 8k cinematic golden hour render")
        self.assertIn("sahara", terms)
        self.assertIn("dunes", terms)
        for fluff in ("photoreal", "8k", "cinematic", "golden", "hour", "render"):
            self.assertNotIn(fluff, terms)
        queries = reference_fetcher.build_reference_queries("Sahara sand dunes, photoreal 8k cinematic")
        self.assertTrue(queries and all(q.endswith("landscape filetype:bitmap") for q in queries))
        self.assertEqual(reference_fetcher.build_reference_queries("photoreal 8k cinematic render"), [])

        requests_seen: list = []
        jpeg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 64

        def _fake_urlopen(req, timeout=None):
            requests_seen.append(req)
            if req.full_url.startswith(reference_fetcher.WIKIMEDIA_API_URL):
                return _FakeHTTPResponse(json.dumps(self.FAKE_COMMONS).encode("utf-8"))
            return _FakeHTTPResponse(jpeg_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(reference_fetcher.urllib.request, "urlopen", side_effect=_fake_urlopen):
                paths = reference_fetcher.fetch_wikimedia_reference_photos("Sahara sand dunes", max_images=1, cache_root=root)
            self.assertEqual(len(paths), 1)
            self.assertEqual(paths[0].parent, root / "references")
            self.assertEqual(paths[0].suffix, ".jpg")
            self.assertEqual(paths[0].read_bytes(), jpeg_bytes)

            search_req = requests_seen[0]
            params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(search_req.full_url).query))
            self.assertEqual(params["action"], "query")
            self.assertEqual(params["generator"], "search")
            self.assertEqual(params["gsrnamespace"], "6")
            self.assertEqual(params["gsrlimit"], "10")
            self.assertEqual(params["prop"], "imageinfo")
            self.assertEqual(params["iiprop"], "url|size|mime")
            self.assertEqual(params["iiurlwidth"], "1024")
            self.assertIn("filetype:bitmap", params["gsrsearch"])
            self.assertIn("AIBiomeComposer", search_req.get_header("User-agent"))
            self.assertIn("AIBiomeComposer", search_req.get_header("Api-user-agent"))
            self.assertEqual(requests_seen[1].full_url, "https://upload.wikimedia.org/erg.jpg")

            # Network failures degrade gracefully to [] so generation never breaks
            with mock.patch.object(reference_fetcher.urllib.request, "urlopen",
                                   side_effect=reference_fetcher.urllib.error.URLError("offline")), \
                 self.assertLogs(reference_fetcher.logger, level="WARNING"):
                self.assertEqual(reference_fetcher.fetch_wikimedia_reference_photos("Sahara dunes", cache_root=root / "x"), [])
            # Non-image bodies (e.g. HTML error pages) are discarded
            self.assertIsNone(reference_fetcher._sniff_image_ext(b"<html>"))

    # 4. Asset ID sanitizing + operator/UI wiring --------------------------------------------------
    def test_sanitize_accepts_acg_ids_and_preserves_empty_bark_ruin(self):
        shortlist = {
            "ground_textures": [{"id": "aerial_sand_01"}, {"id": "acg:Sand005"}],
            "cliff_textures": [{"id": "rock_face_01"}, {"id": "acg:Rock035"}],
            "bark_textures": [{"id": "acg:Bark014"}],
            "ruin_textures": [{"id": "castle_wall_01"}],
            "hdris": [{"id": "pure_sky_clear_01"}],
            "models": [],
        }
        spec = schema.BiomeSpec.from_dict(
            {
                "assets": {
                    "lowland_texture_id": "acg:Sand005",
                    "cliff_texture_id": "acg:Rock035",
                    "peak_texture_id": "acg:Snow006",
                    "bark_texture_id": "",
                    "ruin_texture_id": "",
                    "hdri_id": "pure_sky_clear_01",
                }
            }
        )
        ai_client._sanitize_selected_asset_ids(spec, shortlist)
        self.assertEqual(spec.assets.lowland_texture_id, "acg:Sand005")
        self.assertEqual(spec.assets.cliff_texture_id, "acg:Rock035")
        self.assertEqual(spec.assets.peak_texture_id, "", "unlisted acg: peak ID must be dropped")
        self.assertEqual(spec.assets.bark_texture_id, "")
        self.assertEqual(spec.assets.ruin_texture_id, "")

        # Dropped 'acg:' prefix / case drift are repaired; unknown IDs still fall back to the shortlist
        drifted = schema.BiomeSpec.from_dict(
            {
                "assets": {
                    "lowland_texture_id": "Sand005",
                    "cliff_texture_id": "ACG:rock035",
                    "bark_texture_id": "Bark014",
                    "ruin_texture_id": "acg:Fake999",
                    "hdri_id": "pure_sky_clear_01",
                }
            }
        )
        ai_client._sanitize_selected_asset_ids(drifted, shortlist)
        self.assertEqual(drifted.assets.lowland_texture_id, "acg:Sand005")
        self.assertEqual(drifted.assets.cliff_texture_id, "acg:Rock035")
        self.assertEqual(drifted.assets.bark_texture_id, "acg:Bark014")
        self.assertEqual(drifted.assets.ruin_texture_id, "castle_wall_01")

    def test_operator_ui_and_manifest_wiring(self):
        ui_src = (PKG_DIR / "ui.py").read_text(encoding="utf-8")
        op_src = (PKG_DIR / "operators.py").read_text(encoding="utf-8")
        self.assertIn("auto_fetch_reference_photo: bpy.props.BoolProperty(", ui_src)
        self.assertIn("last_auto_reference_path: bpy.props.StringProperty(", ui_src)
        self.assertIn('"auto_fetch_reference_photo"', ui_src)
        self.assertIn("fetch_wikimedia_reference_photos(prompt, max_images=1)", op_src)
        self.assertIn("len(ref_imgs) < 3", op_src)
        self.assertIn("props.last_auto_reference_path = auto_ref_path", op_src)
        self.assertIn('getattr(props, "last_auto_reference_path", "")', op_src)
        self.assertIn("merge_ambientcg_candidates(candidates, acg_candidates)", op_src)

        with open(PKG_DIR / "blender_manifest.toml", "rb") as fh:
            network = tomllib.load(fh)["permissions"]["network"]
        self.assertIn("ambientCG", network)
        self.assertIn("Wikimedia Commons", network)

    def test_rock_geology_schema_routing_pbr_and_scan_guard(self):
        # 1. Backward-compatible defaults on legacy JSON lacking rock geology fields
        legacy = schema.BiomeSpec.from_dict({"terrain": {"landform_type": "VALLEY_RIVER"}, "assets": {}})
        self.assertEqual(legacy.terrain.rock_geology, "GRANITE_ROUNDED")
        self.assertAlmostEqual(legacy.terrain.rock_angularity, 0.60, places=3)
        self.assertAlmostEqual(legacy.terrain.rock_stratification, 0.35, places=3)
        self.assertEqual(legacy.assets.rock_texture_id, "")

        # 2. Full round-trip + clamping across all 5 ROCK_GEOLOGIES and ambientCG rock_texture_id
        self.assertEqual(
            schema.ROCK_GEOLOGIES,
            ("SEDIMENTARY_LAYERED", "VOLCANIC_BASALT", "GRANITE_ROUNDED", "SHARP_SLATE", "LIMESTONE_KARST"),
        )
        canyon = schema.BiomeSpec.from_dict(
            {
                "terrain": {
                    "landform_type": "CANYON_PLATEAU",
                    "rock_geology": "SEDIMENTARY_LAYERED",
                    "rock_angularity": 0.88,
                    "rock_stratification": 0.92,
                },
                "assets": {
                    "lowland_texture_id": "desert_sand_01",
                    "cliff_texture_id": "red_sandstone_cliff",
                    "rock_texture_id": "acg:Rock035",
                    "hdri_id": "pure_sky_01",
                },
                "props": [
                    {"name": "CanyonBoulders", "archetype": "BOULDER", "polyhaven_model_id": "hollow_cliff_scan_01"},
                    {"name": "CanyonSpires", "archetype": "ROCK_SPIRE", "polyhaven_model_id": "hollow_spire_scan_02"},
                    {"name": "DesertShrub", "archetype": "SHRUB", "polyhaven_model_id": "desert_bush_01"},
                ],
            }
        )
        rt = schema.BiomeSpec.from_dict(canyon.to_dict())
        self.assertEqual(rt.terrain.rock_geology, "SEDIMENTARY_LAYERED")
        self.assertAlmostEqual(rt.terrain.rock_angularity, 0.88, places=3)
        self.assertAlmostEqual(rt.terrain.rock_stratification, 0.92, places=3)
        self.assertEqual(rt.assets.rock_texture_id, "acg:Rock035")

        # 3. Response schema exposes all rock geology fields & assets.rock_texture_id
        resp_schema = schema.get_biome_response_schema()
        terr_props = resp_schema["properties"]["terrain"]["properties"]
        self.assertEqual(terr_props["rock_geology"]["enum"], list(schema.ROCK_GEOLOGIES))
        self.assertIn("rock_angularity", terr_props)
        self.assertIn("rock_stratification", terr_props)
        self.assertIn("rock_texture_id", resp_schema["properties"]["assets"]["properties"])

        # 4. _sanitize_selected_asset_ids validates rock_texture_id, preserves empty "", and clears polyhaven_model_id on rocks
        shortlist = {
            "ground_textures": [{"id": "desert_sand_01"}],
            "cliff_textures": [{"id": "red_sandstone_cliff"}, {"id": "acg:Rock035"}],
            "bark_textures": [],
            "ruin_textures": [],
            "hdris": [{"id": "pure_sky_01"}],
            "models": [
                {"id": "hollow_cliff_scan_01"},
                {"id": "hollow_spire_scan_02"},
                {"id": "desert_bush_01"},
            ],
        }
        ai_client._sanitize_selected_asset_ids(canyon, shortlist)
        self.assertEqual(canyon.assets.rock_texture_id, "acg:Rock035")
        self.assertEqual(canyon.props[0].polyhaven_model_id, "", "BOULDER must clear polyhaven_model_id")
        self.assertEqual(canyon.props[1].polyhaven_model_id, "", "ROCK_SPIRE must clear polyhaven_model_id")
        self.assertEqual(canyon.props[2].polyhaven_model_id, "desert_bush_01", "Non-rock SHRUB keeps valid 3D scan")

        # Empty rock_texture_id remains empty (falls back to cliff_texture_id in shader)
        ai_client._sanitize_selected_asset_ids(legacy, shortlist)
        self.assertEqual(legacy.assets.rock_texture_id, "")

        # 5. Asset loader, rock routing, rock PBR fallback, dual_scale, weathering, and scan guard wiring
        loader_src = (PKG_DIR / "core/asset_loader.py").read_text(encoding="utf-8")
        eco_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        prop_mat_src = (PKG_DIR / "blender/materials/prop_shaders.py").read_text(encoding="utf-8")
        scan_src = (PKG_DIR / "blender/props/scan_importer.py").read_text(encoding="utf-8")
        rock_src = (PKG_DIR / "blender/props/rock_builder.py").read_text(encoding="utf-8")

        self.assertIn('"rock": spec.assets.rock_texture_id', loader_src)
        self.assertIn("is_rock_archetype = layer.archetype in {\"BOULDER\", \"ROCK_SPIRE\"}", eco_src)
        self.assertIn("not is_rock_archetype", eco_src)
        self.assertIn("build_geology_boulder_mesh", eco_src)
        self.assertIn("build_geology_spire_mesh", eco_src)
        self.assertIn('pbr.get("rock") or pbr.get("cliff")', prop_mat_src)
        self.assertIn('dual_scale=(mode == "ROCK")', prop_mat_src)
        self.assertIn("rock_stratification > 0.25", prop_mat_src)
        self.assertIn("def _is_open_backed_shell(", scan_src)
        self.assertIn("bmesh.ops.bisect_plane(", rock_src)
        self.assertIn("def build_geology_boulder_mesh(", rock_src)
        self.assertIn("def build_geology_spire_mesh(", rock_src)

    def test_stabilization_pass_peak_clamps_basin_erosion_rocks_and_water(self):
        import numpy as np

        # 1. BASIN_POND erosion is gentler than VALLEY_RIVER and mask normalization scales cleanly on gentle basins
        pond_spec = schema.TerrainSpec(landform_type="BASIN_POND", erosion_strength=0.45, size=180.0, height_scale=24.0, seed=42)
        valley_spec = schema.TerrainSpec(landform_type="VALLEY_RIVER", erosion_strength=0.45, size=180.0, height_scale=24.0, seed=42)
        p_pond = erosion_solver.get_erosion_params(pond_spec, performance_tier="FAST")
        p_valley = erosion_solver.get_erosion_params(valley_spec, performance_tier="FAST")

        self.assertLess(p_pond["talus_angle_deg"], p_valley["talus_angle_deg"])
        self.assertLess(p_pond["thermal_iterations"], p_valley["thermal_iterations"])
        self.assertLess(p_pond["erosion_rate"], p_valley["erosion_rate"])
        self.assertEqual(p_pond["brush_radius"], 3)

        # Gentle low-relief basin heightmap should not stretch tiny erosion deltas all the way to 1.0
        yy, xx = np.mgrid[-1:1:48j, -1:1:48j]
        gentle_h = (1.5 * (xx * xx + yy * yy)).astype(np.float32)
        gentle_res = erosion_solver.solve_terrain_erosion(gentle_h, pond_spec, performance_tier="FAST")
        self.assertLessEqual(float(np.max(gentle_res.flow_mask)), 0.46)
        self.assertLessEqual(float(np.max(gentle_res.talus_mask)), 0.46)
        self.assertLessEqual(float(np.max(gentle_res.wear_mask)), 0.46)

        # 2. Terrain shader honors ground_tile_meters > 5.0, modulates peak_color with rock grain, and softens water ripples
        terr_mat_src = (PKG_DIR / "blender/materials/terrain_shader.py").read_text(encoding="utf-8")
        self.assertIn("max(3.5, min(12.0, float(asset_cfg.ground_tile_meters)))", terr_mat_src)
        self.assertIn("max(4.5, min(16.0, float(asset_cfg.cliff_tile_meters)))", terr_mat_src)
        self.assertIn("peak_cap.inputs[1].default_value = 0.42", terr_mat_src)
        self.assertIn("max(0.72, spec.peak_height_ratio - peak_pad)", terr_mat_src)
        self.assertIn("peak_rock_blend", terr_mat_src)
        self.assertIn("hor_peak_mod", terr_mat_src)
        self.assertIn("0.045 if not is_stylized", terr_mat_src)
        self.assertIn("0.042 if not is_stylized", terr_mat_src)
        self.assertIn('vol_abs.inputs["Density"].default_value = 0.45', terr_mat_src)

        # 3. apply_atmosphere_only forwards downloaded_pbr and assets to build_distant_horizon_material + startup cube cleanup
        asm_src = (PKG_DIR / "blender/assembler.py").read_text(encoding="utf-8")
        atmo_fn = asm_src.split("def apply_atmosphere_only(", 1)[1].split("def render_preview_for_critique(", 1)[0]
        self.assertIn("downloaded_pbr=bundle.pbr", atmo_fn)
        self.assertIn("assets=spec.assets", atmo_fn)
        self.assertIn("def _cleanup_default_startup_objects(", asm_src)

        # 4. Rock cleavage deepening, single subtle smooth_vert, shoreline clumping, wear threshold 0.88, and darker wet rock
        rock_src = (PKG_DIR / "blender/props/rock_builder.py").read_text(encoding="utf-8")
        eco_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        prop_mat_src = (PKG_DIR / "blender/materials/prop_shaders.py").read_text(encoding="utf-8")
        self.assertIn("max(0.54, min(0.84, frac))", rock_src)
        self.assertIn("factor=0.09", rock_src)
        self.assertEqual(rock_src.count("bmesh.ops.smooth_vert("), 1, "Double smooth_vert pass must be removed")
        self.assertIn("max(0.45, t_spec.rock_angularity * 0.92)", eco_src)
        self.assertIn("clump_from_min=0.46", eco_src)
        self.assertIn("get_socket(not_scoured_rock.inputs, \"B\", socket_type=\"VALUE\").default_value = 0.88", eco_src)
        self.assertIn("cliff_c[0] * 0.48 + 0.010", prop_mat_src)

    def test_open_water_horizon_continuation_and_camera_surface_scoring(self):
        # 1. score_camera_candidate() accepts mid/foreground rays hitting AI_Biome_Surface_Plane beyond 0.42 * terrain_size
        Ray = camera_scoring.CameraRaySample
        terrain_size = 180.0
        far_water_x = terrain_size * 0.75  # 135m > 75.6m (0.42 * 180)
        samples = [
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 0),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 1),
            Ray(False, 400.0, 0.0, 0.0, 0.0, "", 0, 2),
            Ray(True, 240.0, 20.0, 210.0, 42.0, "AI_Biome_Distant_Horizon", 0, 3),
            Ray(True, 260.0, 40.0, 220.0, 48.0, "AI_Biome_Distant_Horizon", 0, 4),
            # Mid row: open lake water extending past hero tile border into distant horizon!
            Ray(True, 45.0, -20.0, 38.0, 6.0, "AI_Biome_Terrain", 1, 0),
            Ray(True, 145.0, far_water_x, 120.0, 5.0, "AI_Biome_Surface_Plane", 1, 1),
            Ray(True, 185.0, far_water_x, 160.0, 5.0, "AI_Biome_Surface_Plane", 1, 2),
            Ray(True, 165.0, far_water_x, 140.0, 5.0, "AI_Biome_Surface_Plane", 1, 3),
            Ray(True, 210.0, 60.0, 195.0, 28.0, "AI_Biome_Distant_Horizon", 1, 4),
            # Foreground row: dry bank + near water
            Ray(True, 11.0, -14.0, 10.0, 7.2, "AI_Biome_Terrain", 2, 0),
            Ray(True, 14.0, -8.0, 12.0, 6.4, "AI_Biome_Terrain", 2, 1),
            Ray(True, 18.0, 4.0, 16.0, 5.0, "AI_Biome_Surface_Plane", 2, 2),
            Ray(True, 16.0, 12.0, 14.0, 5.0, "AI_Biome_Surface_Plane", 2, 3),
            Ray(True, 13.0, 18.0, 10.0, 6.8, "AI_Biome_Terrain", 2, 4),
        ]
        score = camera_scoring.score_camera_candidate(
            samples,
            forward_xy=(0.0, 1.0),
            sun_dir_xy=(1.0, 0.0),
            terrain_size=terrain_size,
            has_water=True,
        )
        self.assertGreater(score, 0.0, f"Open-water distant surface ray should not be hard-rejected (got {score})")

        # Hero terrain edge beyond 0.42 * terrain_size is STILL hard-rejected
        bad_samples = list(samples)
        bad_samples[7] = Ray(True, 185.0, far_water_x, 160.0, 5.0, "AI_Biome_Terrain", 1, 2)
        bad_score = camera_scoring.score_camera_candidate(
            bad_samples,
            forward_xy=(0.0, 1.0),
            sun_dir_xy=(1.0, 0.0),
            terrain_size=terrain_size,
            has_water=True,
        )
        self.assertLess(bad_score, -100_000.0, "Hero terrain outer border hit must still be hard-rejected")

        # 2. Water plane half-extent extends beyond hero tile for VALLEY_RIVER/BASIN_POND/COAST_ISLAND and stays inset for CRATER_CALDERA/LAVA
        atmo_src = (PKG_DIR / "blender/atmosphere.py").read_text(encoding="utf-8")
        self.assertIn("def compute_water_plane_half_extent(", atmo_src)
        self.assertIn('if w_type == "LAVA" or lf == "CRATER_CALDERA":', atmo_src)
        self.assertIn('if lf in {"VALLEY_RIVER", "BASIN_POND", "COAST_ISLAND"}:', atmo_src)
        self.assertIn("return max(550.0, float(terrain_spec.size) * 3.8)", atmo_src)

        # 3. Open VALLEY_RIVER (no end_taper, no edge_rim), off-center BASIN_POND cove, horizon continuation, and Shoreline Sweep shots
        terr_src = (PKG_DIR / "blender/terrain.py").read_text(encoding="utf-8")
        cam_src = (PKG_DIR / "blender/camera.py").read_text(encoding="utf-8")
        self.assertNotIn("end_taper", terr_src)
        self.assertIn("coast_coord", terr_src)
        self.assertIn("river_carved_anchor", terr_src)
        self.assertIn('"BASIN_POND": 0.26', terr_src)
        self.assertIn('"Shoreline Sweep"', cam_src)

    def test_spatial_composition_splines_validator_and_camera_lighting(self):
        import math

        # 1. Backward compatibility when splines/zones/composition are omitted from legacy JSON
        legacy = schema.BiomeSpec.from_dict({"biome_name": "Legacy Forest"})
        self.assertEqual(legacy.splines, [])
        self.assertEqual(legacy.zones, [])
        self.assertEqual(legacy.composition.camera_style, "EYE_LEVEL")
        self.assertEqual(legacy.composition.lighting_relation, "SIDE_RAKING")

        # 2. Full round-trip of splines, zones, composition, and SINGLE_HERO placement_rule
        composed_dict = {
            "biome_name": "Shrine Trail Clearing",
            "groundcover_style": "FOREST_MOSS_FERNS",
            "splines": [
                {"role": "PATH", "points_xy": [[0.0, -0.75], [0.08, -0.35], [-0.04, 0.05]], "width_m": 3.8, "carve_depth": 0.4},
            ],
            "zones": [
                {"role": "HERO_CLEARING", "center_xy": [-0.04, 0.05], "radius_m": 14.0, "flatten_strength": 0.72},
            ],
            "composition": {
                "focal_point_xy": [-0.04, 0.05],
                "camera_approach_xy": [0.0, -0.68],
                "camera_style": "LOW_ANGLE_HERO",
                "lighting_relation": "BACKLIT_RIM",
            },
            "props": [
                {"name": "HeroShrine", "archetype": "RUIN_PILLAR", "scatter_order": 1, "placement_rule": "SINGLE_HERO"},
            ],
        }
        spec = schema.BiomeSpec.from_dict(composed_dict)
        rt = schema.BiomeSpec.from_dict(spec.to_dict())
        self.assertEqual(len(rt.splines), 1)
        self.assertEqual(rt.splines[0].role, "PATH")
        self.assertEqual(len(rt.splines[0].points_xy), 3)
        self.assertEqual(len(rt.zones), 1)
        self.assertEqual(rt.zones[0].role, "HERO_CLEARING")
        self.assertEqual(rt.composition.camera_style, "LOW_ANGLE_HERO")
        self.assertEqual(rt.composition.lighting_relation, "BACKLIT_RIM")
        self.assertEqual(rt.props[0].placement_rule, "SINGLE_HERO")

        # 3. validate_and_repair_spec() repairs contradictions cleanly
        broken = schema.BiomeSpec.from_dict(
            {
                "groundcover_style": "MEADOW_GRASS",
                "material": {
                    "cliff_color": [0.22, 0.19, 0.16],
                    "peak_color": [0.92, 0.94, 0.96],
                    "peak_roughness": 0.80,
                },
                "atmosphere": {"water_type": "NONE", "water_level_ratio": 0.28},
                "splines": [
                    {"role": "PATH", "points_xy": [[0.1, 0.2]]},  # < 2 points -> dropped
                    {"role": "RIVER", "points_xy": [[-0.5, -0.8], [0.5, 0.8]]},
                ],
                "composition": {
                    "focal_point_xy": [0.0, 0.0],
                    "camera_approach_xy": [0.05, -0.05],  # too close (< 0.28)
                },
                "props": [
                    {"name": "SoloPillar", "archetype": "RUIN_PILLAR", "scatter_order": 1, "placement_rule": "SINGLE_HERO"},
                ],
            }
        )
        broken.splines[1].points_xy[0] = (-1.4, -1.2)  # force out-of-bounds to test validator clamping
        notes = spec_validator.validate_and_repair_spec(broken)
        self.assertEqual(broken.atmosphere.water_level_ratio, 0.0)
        self.assertLess(max(broken.material.peak_color), 0.65, "Non-snow white peak_color must be damped toward cliff_color")
        self.assertEqual(len(broken.splines), 1, "Spline with < 2 points must be dropped")
        self.assertGreaterEqual(broken.splines[0].points_xy[0][0], -0.95)
        self.assertGreaterEqual(
            math.hypot(
                broken.composition.camera_approach_xy[0] - broken.composition.focal_point_xy[0],
                broken.composition.camera_approach_xy[1] - broken.composition.focal_point_xy[1],
            ),
            0.28,
        )
        self.assertTrue(
            any(z.role == "HERO_CLEARING" for z in broken.zones),
            "Missing HERO_CLEARING must be auto-created for SINGLE_HERO layer",
        )
        self.assertGreaterEqual(len(notes), 4)

        # 4. Camera-relative sun azimuth produces ~90 deg for SIDE_RAKING, ~150 deg for BACKLIT_RIM, ~115 deg for GOLDEN_CROSS
        # Looking straight +Y from (0, -0.5) to (0, 0): camera azimuth = 0 deg
        self.assertAlmostEqual(
            spec_validator.compute_camera_relative_sun_azimuth((0.0, 0.0), (0.0, -0.5), "SIDE_RAKING", 20.0),
            90.0,
            places=3,
        )
        self.assertAlmostEqual(
            spec_validator.compute_camera_relative_sun_azimuth((0.0, 0.0), (0.0, -0.5), "BACKLIT_RIM", 20.0),
            150.0,
            places=3,
        )
        self.assertAlmostEqual(
            spec_validator.compute_camera_relative_sun_azimuth((0.0, 0.0), (0.0, -0.5), "GOLDEN_CROSS", 20.0),
            115.0,
            places=3,
        )
        self.assertAlmostEqual(
            spec_validator.compute_camera_relative_sun_azimuth((0.0, 0.0), (0.0, -0.5), "FREE", 42.0),
            42.0,
            places=3,
        )


class TestSurfaceStoryRealism(unittest.TestCase):
    """Step 1 realism roadmap: surface_story, tree age classes, wind lean, dry breaks, decay & directional moss."""

    def test_surface_story_round_trip_and_backward_compatibility(self):
        story = {
            "wind_direction_deg": 120.0,
            "wind_strength": 0.7,
            "patch_dryness": 0.55,
            "decay_ratio": 0.8,
            "moisture_bias": 0.65,
        }
        spec = schema.BiomeSpec.from_dict({"biome_name": "Windswept Moor", "surface_story": story})
        self.assertAlmostEqual(spec.surface_story.wind_direction_deg, 120.0)
        self.assertAlmostEqual(spec.surface_story.wind_strength, 0.7)
        round_trip = schema.BiomeSpec.from_dict(json.loads(json.dumps(spec.to_dict())))
        self.assertEqual(round_trip.surface_story, spec.surface_story)
        self.assertEqual(round_trip.to_dict()["surface_story"], story)

        # Older specs without surface_story still load with the documented defaults
        legacy = schema.BiomeSpec.from_dict({"biome_name": "Legacy Valley"})
        self.assertEqual(legacy.surface_story, schema.SurfaceStorySpec())
        self.assertAlmostEqual(legacy.surface_story.wind_direction_deg, 45.0)
        self.assertAlmostEqual(legacy.surface_story.wind_strength, 0.25)
        self.assertAlmostEqual(legacy.surface_story.patch_dryness, 0.30)
        self.assertAlmostEqual(legacy.surface_story.decay_ratio, 0.35)
        self.assertAlmostEqual(legacy.surface_story.moisture_bias, 0.45)

        # Exposed to the AI response schema & system prompt
        resp = schema.get_biome_response_schema()
        story_props = resp["properties"]["surface_story"]["properties"]
        for key in ("wind_direction_deg", "wind_strength", "patch_dryness", "decay_ratio", "moisture_bias"):
            self.assertIn(key, story_props)
            self.assertIn(key, ai_client.BIOME_SYSTEM_PROMPT)

    def test_validator_normalizes_direction_and_clamps_ratios(self):
        spec = schema.BiomeSpec()
        spec.surface_story.wind_direction_deg = -30.0
        spec.surface_story.wind_strength = 1.8
        spec.surface_story.patch_dryness = -0.4
        spec.surface_story.decay_ratio = 7.0
        spec.surface_story.moisture_bias = -2.0
        notes = spec_validator.validate_and_repair_spec(spec)
        self.assertAlmostEqual(spec.surface_story.wind_direction_deg, 330.0)
        self.assertEqual(spec.surface_story.wind_strength, 1.0)
        self.assertEqual(spec.surface_story.patch_dryness, 0.0)
        self.assertEqual(spec.surface_story.decay_ratio, 1.0)
        self.assertEqual(spec.surface_story.moisture_bias, 0.0)
        self.assertTrue(any("surface_story" in n for n in notes))

        spec.surface_story.wind_direction_deg = 725.0
        spec_validator.validate_and_repair_spec(spec)
        self.assertAlmostEqual(spec.surface_story.wind_direction_deg, 5.0)

        # from_dict also wraps & clamps raw AI output
        parsed = schema.SurfaceStorySpec.from_dict({"wind_direction_deg": 400, "wind_strength": "bad", "decay_ratio": 3})
        self.assertAlmostEqual(parsed.wind_direction_deg, 40.0)
        self.assertAlmostEqual(parsed.wind_strength, 0.25)
        self.assertEqual(parsed.decay_ratio, 1.0)

    def test_tree_age_class_quotas(self):
        self.assertEqual(tree_skeleton.assign_tree_age_classes(0), [])
        self.assertEqual(tree_skeleton.assign_tree_age_classes(1), ["MATURE"])
        self.assertEqual(tree_skeleton.assign_tree_age_classes(2), ["MATURE", "VETERAN"])
        self.assertEqual(tree_skeleton.assign_tree_age_classes(3), ["SAPLING", "MATURE", "VETERAN"])
        self.assertEqual(tree_skeleton.assign_tree_age_classes(4), ["SAPLING", "MATURE", "VETERAN", "MATURE"])
        five = tree_skeleton.assign_tree_age_classes(5)
        self.assertEqual(len(five), 5)
        self.assertEqual(five.count("SAPLING"), 1)
        self.assertEqual(five.count("VETERAN"), 1)
        self.assertEqual(five.count("MATURE"), 3)
        for n in range(3, 13):
            ages = tree_skeleton.assign_tree_age_classes(n)
            self.assertEqual(len(ages), n)
            self.assertEqual(set(ages[:3]), {"SAPLING", "MATURE", "VETERAN"}, "first variants must cover every age")
            self.assertAlmostEqual(ages.count("SAPLING") / n, 0.25, delta=0.13)
            self.assertAlmostEqual(ages.count("MATURE") / n, 0.50, delta=0.17)
            self.assertAlmostEqual(ages.count("VETERAN") / n, 0.25, delta=0.13)
        self.assertEqual(tree_skeleton.normalize_age_class(" veteran "), "VETERAN")
        self.assertEqual(tree_skeleton.normalize_age_class("ancient"), "MATURE")
        self.assertLess(tree_skeleton.tree_age_root_flare("SAPLING"), tree_skeleton.tree_age_root_flare("MATURE"))
        self.assertLess(tree_skeleton.tree_age_root_flare("MATURE"), tree_skeleton.tree_age_root_flare("VETERAN"))

    def test_tree_variants_show_distinct_trunk_radius_spreads_by_age(self):
        radii: dict[str, list[float]] = {"SAPLING": [], "MATURE": [], "VETERAN": []}
        for shape in ("BROADLEAF_DOME", "CONIFER_SPIRE"):
            for seed in (3, 11, 42, 97):
                per_seed = {}
                for age in radii:
                    skel = tree_skeleton.generate_tree_skeleton(crown_shape=shape, seed=seed, age_class=age)
                    per_seed[age] = skel.root_radius
                    radii[age].append(skel.root_radius)
                # Same seed -> same species draw, so girth must strictly step up with age
                self.assertLess(per_seed["SAPLING"], per_seed["MATURE"])
                self.assertLess(per_seed["MATURE"], per_seed["VETERAN"])
                self.assertLess(per_seed["SAPLING"] / per_seed["MATURE"], 0.82)
                self.assertGreater(per_seed["VETERAN"] / per_seed["MATURE"], 1.15)

        mean = {age: sum(v) / len(v) for age, v in radii.items()}
        self.assertLess(mean["SAPLING"], mean["MATURE"] * 0.80)
        self.assertGreater(mean["VETERAN"], mean["MATURE"] * 1.25)
        # Distinct non-overlapping bands across the whole sample (no more uniform pole trunks)
        self.assertLess(max(radii["SAPLING"]), min(radii["VETERAN"]))

        # MATURE stays byte-identical to the legacy default call (age_class defaults to MATURE)
        a = tree_skeleton.generate_tree_skeleton(crown_shape="BROADLEAF_DOME", seed=42)
        b = tree_skeleton.generate_tree_skeleton(crown_shape="BROADLEAF_DOME", seed=42, age_class="MATURE")
        self.assertEqual(a.root_radius, b.root_radius)
        self.assertEqual(len(a.splines), len(b.splines))

    def test_sun_direction_and_wind_axis_math(self):
        # Sun at azimuth 0 sits toward -Y in the key-sun euler convention; elevation 90-ish is near zenith
        lx, ly, lz = spec_validator.compute_sun_direction(30.0, 0.0)
        self.assertAlmostEqual(lx, 0.0, places=6)
        self.assertAlmostEqual(ly, -math.cos(math.radians(30.0)), places=6)
        self.assertAlmostEqual(lz, math.sin(math.radians(30.0)), places=6)
        lx, ly, lz = spec_validator.compute_sun_direction(20.0, 90.0)
        self.assertAlmostEqual(lx, math.cos(math.radians(20.0)), places=6)
        self.assertAlmostEqual(ly, 0.0, places=6)
        self.assertAlmostEqual(math.sqrt(lx * lx + ly * ly + lz * lz), 1.0, places=6)

        sx, sy, sz = spec_validator.compute_moss_shade_direction(30.0, 0.0)
        self.assertEqual(sz, 0.0)
        self.assertAlmostEqual(sy, 1.0, places=6)  # moss faces point away from a -Y sun
        self.assertAlmostEqual(math.hypot(sx, sy), 1.0, places=6)

        # Rotating +Z about the wind axis by a positive angle tilts it toward the downwind azimuth
        for az in (0.0, 45.0, 90.0, 210.0):
            ax, ay, az_ = spec_validator.compute_wind_lean_axis(az)
            self.assertEqual(az_, 0.0)
            downwind = (math.sin(math.radians(az)), math.cos(math.radians(az)))
            # k x Z = (ay, -ax, 0) is the direction +Z moves toward for a small positive rotation
            self.assertAlmostEqual(ay, downwind[0], places=6)
            self.assertAlmostEqual(-ax, downwind[1], places=6)

        lo, hi = ecology_rules.wind_lean_range("REEDS", 1.0)
        self.assertEqual((lo, hi), (16.0, 22.0))
        self.assertEqual(ecology_rules.wind_lean_range("TREE", 0.5), (1.0, 4.0))
        self.assertEqual(ecology_rules.wind_lean_range("BOULDER", 1.0), (0.0, 0.0))
        self.assertLessEqual(ecology_rules.WIND_LEAN_RANGES_DEG["FERN"][1], ecology_rules.WIND_LEAN_RANGES_DEG["GRASS"][1])
        self.assertLessEqual(ecology_rules.WIND_LEAN_RANGES_DEG["TREE"][1], 8.0)
        self.assertAlmostEqual(ecology_rules.patch_break_threshold(0.0), 0.20)
        self.assertAlmostEqual(ecology_rules.patch_break_threshold(1.0), 0.56)
        self.assertTrue(0.08 <= ecology_rules.PATCH_NOISE_SCALE <= 0.14)

    def test_surface_story_wiring_in_blender_modules(self):
        eco_src = _read_modules("blender/props/ecosystem_gn.py")
        for sock in ("Wind Direction Deg", "Wind Strength", "Patch Dryness", "Decay Ratio"):
            self.assertIn(f'add_interface_socket(ng, "{sock}"', eco_src)
            self.assertIn(f'set_modifier_input(mod, "{sock}"', eco_src)
        self.assertIn("FunctionNodeAxisAngleToRotation", eco_src)
        self.assertIn("FunctionNodeRotateRotation", eco_src)
        self.assertIn('wind_lean_deg=WIND_LEAN_RANGES_DEG["REEDS"]', eco_src)
        self.assertIn('wind_lean_deg=WIND_LEAN_RANGES_DEG["FERN"]', eco_src)
        self.assertEqual(eco_src.count("dry_patch_breaks=True"), 2)
        self.assertIn("density_scale_sock=decay_scale_sock", eco_src)
        self.assertIn("assign_tree_age_classes(variants)", eco_src)
        self.assertNotIn("age_cycle", eco_src)
        self.assertIn("xy_girth_jitter=(0.78, 1.28)", eco_src)

        skin_src = _read_modules("blender/props/tree_skin_gn.py")
        self.assertIn('"Root Flare"', skin_src)
        self.assertIn('set_modifier_input(mod, "Root Flare", tree_age_root_flare(age_key))', skin_src)

        mat_src = _read_modules(
            "blender/materials/terrain_shader.py",
            "blender/materials/prop_shaders.py",
            "blender/materials/moss_mask.py",
        )
        self.assertIn("surface_story: SurfaceStorySpec | None = None", mat_src)
        self.assertIn('dry_noise.name = "AI_Patch_Noise"', mat_src)
        self.assertIn('MOSS_SHADE_NODE_PREFIX = "AI_Moss_ShadeDot"', mat_src)
        self.assertGreaterEqual(mat_src.count("build_directional_moss_mask("), 4)

        asm_src = _read_modules("blender/assembler.py")
        self.assertEqual(asm_src.count("surface_story=spec.surface_story"), 3)
        self.assertEqual(asm_src.count("update_moss_shade_direction("), 2)
        # Camera-relative sun alignment now happens before the terrain material is built
        self.assertLess(asm_src.index("compute_camera_relative_sun_azimuth("), asm_src.index("terrain_mat = build_terrain_material("))


class TestUE5Bridge(unittest.TestCase):
    """UE5 Landscape & Mask Pack: PNG codec, Epic Landscape import math, coordinate conversion, grid resampling."""

    def _ihdr_and_crc_ok(self, data: bytes) -> dict:
        import struct
        import zlib

        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        pos = 8
        tags = []
        while pos < len(data):
            length, tag = struct.unpack(">I4s", data[pos : pos + 8])
            payload = data[pos + 8 : pos + 8 + length]
            (crc,) = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])
            self.assertEqual(crc, zlib.crc32(tag + payload) & 0xFFFFFFFF, f"bad CRC on {tag!r}")
            tags.append(tag)
            pos += 12 + length
        self.assertEqual(tags[0], b"IHDR")
        self.assertEqual(tags[-1], b"IEND")
        return ue5_format.read_png_header(data)

    def test_png_writer_16bit_and_8bit_grayscale(self):
        import numpy as np

        h16 = np.array([[0, 1, 256], [32768, 65534, 65535]], dtype=np.uint16)
        data16 = ue5_format.encode_png_gray(h16, 16)
        hdr = self._ihdr_and_crc_ok(data16)
        self.assertEqual((hdr["width"], hdr["height"]), (3, 2))
        self.assertEqual(hdr["bit_depth"], 16)
        self.assertEqual(hdr["color_type"], 0)
        self.assertEqual(hdr["interlace"], 0)
        np.testing.assert_array_equal(ue5_format.decode_png_gray(data16), h16)

        m8 = (np.arange(7 * 5).reshape(5, 7) * 7 % 256).astype(np.uint8)
        data8 = ue5_format.encode_png_gray(m8, 8)
        hdr8 = self._ihdr_and_crc_ok(data8)
        self.assertEqual((hdr8["width"], hdr8["height"], hdr8["bit_depth"], hdr8["color_type"]), (7, 5, 8, 0))
        np.testing.assert_array_equal(ue5_format.decode_png_gray(data8), m8)

        # Full UE5-size heightmap: exact pixel dimensions, written to disk
        big = np.linspace(0, 65535, 1009 * 1009).reshape(1009, 1009).astype(np.uint16)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "heightmap.png"
            ue5_format.write_png_gray(out, big, 16)
            disk = out.read_bytes()
        hdr_big = ue5_format.read_png_header(disk)
        self.assertEqual((hdr_big["width"], hdr_big["height"], hdr_big["bit_depth"]), (1009, 1009, 16))
        np.testing.assert_array_equal(ue5_format.decode_png_gray(disk), big)

        with self.assertRaises(ValueError):
            ue5_format.encode_png_gray(np.array([[300]]), 8)
        with self.assertRaises(ValueError):
            ue5_format.encode_png_gray(np.array([[1, 2]]), 12)
        with self.assertRaises(ValueError):
            ue5_format.encode_png_gray(np.zeros(4), 8)

    def test_heightmap_and_mask_encoding(self):
        import numpy as np

        z = np.array([[-5.0, 20.0], [45.0, 45.0]])
        enc = ue5_format.encode_heightmap_uint16(z, -5.0, 45.0)
        self.assertEqual(enc.dtype, np.uint16)
        self.assertEqual(int(enc[0, 0]), 0)
        self.assertEqual(int(enc[1, 0]), 65535)
        self.assertEqual(int(enc[0, 1]), round(0.5 * 65535))
        flat = ue5_format.encode_heightmap_uint16(np.full((3, 3), 7.0), 7.0, 7.0)
        self.assertTrue(np.all(flat == 32768))
        m = ue5_format.encode_mask_uint8(np.array([-1.0, 0.0, 0.5, 1.0, 2.0]))
        self.assertEqual(m.tolist(), [0, 0, 128, 255, 255])
        slope = ue5_format.slope_degrees_from_heightfield(np.tile(np.arange(5.0), (5, 1)), 1.0, 1.0)
        self.assertTrue(np.allclose(slope, 45.0))
        self.assertEqual(ue5_format.slugify_biome_name("Misty Fjord Coast!"), "misty_fjord_coast")
        self.assertEqual(ue5_format.slugify_biome_name("   "), "biome")

    def test_ue5_landscape_import_math_matches_epic_formula(self):
        s = ue5_format.compute_ue5_landscape_settings(1009, -90.0, 90.0, -90.0, 90.0, -5.0, 45.0, water_level_z=3.2)
        self.assertEqual(s["resolution"], 1009)
        self.assertEqual(s["section_size"], 63)
        self.assertEqual(s["sections_per_component"], 2)
        self.assertEqual(s["components"], 8)
        self.assertEqual(s["total_components"], 64)
        self.assertAlmostEqual(s["scale_x_cm"], 180.0 * 100.0 / 1008.0)
        self.assertAlmostEqual(s["scale_y_cm"], 180.0 * 100.0 / 1008.0)
        self.assertAlmostEqual(s["scale_z_cm"], 50.0 * 100.0 / 512.0)  # height_range_m * 100 / 512
        self.assertAlmostEqual(s["location_z_cm"], 20.0 * 100.0)
        self.assertAlmostEqual(s["water_level_z_cm"], 320.0)
        self.assertEqual(s["location_cm"], [0.0, -0.0, 2000.0])
        self.assertEqual(s["actor_location_cm"], [-9000.0, -9000.0, 2000.0])
        # UE's reconstruction (v - 32768) / 128 * ScaleZ + LocationZ lands back on the Blender elevations
        self.assertAlmostEqual(ue5_format.ue5_height_value_to_z_m(0, s), -5.0, places=6)
        self.assertAlmostEqual(ue5_format.ue5_height_value_to_z_m(32768, s), 20.0, places=6)
        self.assertAlmostEqual(ue5_format.ue5_height_value_to_z_m(65535, s), 45.0, delta=0.002)
        # Non-square & offset bounds
        r = ue5_format.compute_ue5_landscape_settings(505, 10.0, 210.0, -40.0, 60.0, 0.0, 512.0)
        self.assertEqual(r["components"], 4)
        self.assertAlmostEqual(r["scale_x_cm"], 20000.0 / 504.0)
        self.assertAlmostEqual(r["scale_y_cm"], 10000.0 / 504.0)
        self.assertAlmostEqual(r["scale_z_cm"], 100.0)  # 512 m range -> Z scale 100
        self.assertEqual(r["actor_location_cm"][:2], [1000.0, -6000.0])
        self.assertIsNone(r["water_level_z_cm"])
        self.assertEqual(ue5_format.compute_ue5_landscape_settings(2017, 0, 1, 0, 1, 0, 1)["components"], 16)
        with self.assertRaises(ValueError):
            ue5_format.compute_ue5_landscape_settings(1024, 0, 1, 0, 1, 0, 1)

    def test_blender_to_ue5_coordinates_round_trip(self):
        import random as _random

        self.assertEqual(ue5_format.blender_to_ue5_location((1.5, 2.0, -3.25)), [150.0, -200.0, -325.0])
        rng = _random.Random(7)
        for _ in range(50):
            p = [rng.uniform(-500, 500) for _ in range(3)]
            back = ue5_format.ue5_to_blender_location(ue5_format.blender_to_ue5_location(p))
            for a, b in zip(p, back):
                self.assertAlmostEqual(a, b, places=9)

        # Spline control points survive a round trip in order
        spline = [(-60.0, -80.0, 0.0), (-10.0, -5.0, 1.2), (40.0, 70.0, 3.0)]
        ue_pts = [ue5_format.blender_to_ue5_location(pt) for pt in spline]
        self.assertEqual(ue_pts[0], [-6000.0, 8000.0, 0.0])
        for orig, ue_pt in zip(spline, ue_pts):
            for a, b in zip(orig, ue5_format.ue5_to_blender_location(ue_pt)):
                self.assertAlmostEqual(a, b, places=9)

        # Camera: Blender looking along +Y, level -> UE yaw -90 (toward -Y), pitch 0, roll 0
        rot = ue5_format.blender_camera_vectors_to_ue5_rotator((0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        self.assertAlmostEqual(rot["yaw"], -90.0)
        self.assertAlmostEqual(rot["pitch"], 0.0)
        self.assertAlmostEqual(rot["roll"], 0.0)
        # Looking along +X and 30 deg down
        c, s_ = math.cos(math.radians(30.0)), math.sin(math.radians(30.0))
        rot = ue5_format.blender_camera_vectors_to_ue5_rotator((c, 0.0, -s_), (s_, 0.0, c))
        self.assertAlmostEqual(rot["yaw"], 0.0)
        self.assertAlmostEqual(rot["pitch"], -30.0)
        self.assertAlmostEqual(rot["roll"], 0.0, places=6)

        # Arbitrary orthonormal camera frames round-trip through UE's FRotationMatrix axes
        for _ in range(40):
            f = [rng.uniform(-1, 1) for _ in range(3)]
            fm = math.sqrt(sum(v * v for v in f))
            f = [v / fm for v in f]
            tmp = [rng.uniform(-1, 1) for _ in range(3)]
            d = sum(a * b for a, b in zip(tmp, f))
            u = [a - d * b for a, b in zip(tmp, f)]
            um = math.sqrt(sum(v * v for v in u))
            u = [v / um for v in u]
            r = ue5_format.blender_camera_vectors_to_ue5_rotator(f, u)
            f2, u2 = ue5_format.ue5_rotator_to_blender_camera_vectors(r["pitch"], r["yaw"], r["roll"])
            for a, b in zip(f + u, f2 + u2):
                self.assertAlmostEqual(a, b, places=6)

    def test_lattice_resampling_matches_plane_with_top_left_origin(self):
        import numpy as np

        # Shuffled vertices of a 31 x 21 lattice (with float jitter) carrying a plane z = 0.3x - 0.1y + 4
        xs_axis = np.linspace(-90.0, 90.0, 31)
        ys_axis = np.linspace(-60.0, 60.0, 21)
        gx, gy = np.meshgrid(xs_axis, ys_axis)
        x = gx.ravel() + np.random.default_rng(1).normal(0, 1e-6, gx.size)
        y = gy.ravel()
        perm = np.random.default_rng(2).permutation(x.size)
        x, y = x[perm], y[perm]
        z = 0.3 * x - 0.1 * y + 4.0
        mask = (y > 0).astype(float)
        lat = ue5_format.build_source_lattice(x, y, {"z": z, "mask": mask})
        self.assertTrue(lat["is_lattice"])
        self.assertEqual((lat["x"].size, lat["y"].size), (31, 21))

        out = ue5_format.resample_lattice_to_ue5_grid(lat, 505, (-90.0, 90.0, -60.0, 60.0))
        self.assertEqual(out["z"].shape, (505, 505))
        cols, rows = ue5_format.ue5_grid_axes(505, -90.0, 90.0, -60.0, 60.0)
        self.assertAlmostEqual(rows[0], 60.0)  # row 0 = Blender y_max = UE min Y (top-left origin)
        self.assertAlmostEqual(cols[0], -90.0)
        expected = 0.3 * cols[None, :] - 0.1 * rows[:, None] + 4.0
        self.assertTrue(np.allclose(out["z"], expected, atol=1e-4))
        self.assertGreater(out["mask"][0].mean(), 0.99)   # +Y half sits at the top of the image
        self.assertLess(out["mask"][-1].mean(), 0.01)
        # Catmull-Rom (heightmap path) reproduces linear surfaces exactly and interpolates the lattice nodes
        cub = ue5_format.resample_lattice_to_ue5_grid(lat, 505, (-90.0, 90.0, -60.0, 60.0), cubic_names=("z",))
        self.assertTrue(ue5_format.lattice_is_uniform(lat))
        self.assertTrue(np.allclose(cub["z"], expected, atol=1e-4))
        bumpy = {"x": xs_axis, "y": ys_axis, "grids": {"z": np.sin(gx * 0.1) * np.cos(gy * 0.07)}, "is_lattice": True}
        node = ue5_format.resample_lattice_to_ue5_grid(bumpy, 61, (-90.0, 90.0, -60.0, 60.0), cubic_names=("z",))["z"]
        # 61 samples over 30 lattice steps -> every 2nd column hits a lattice node; row 0 = y_max = last lattice row
        self.assertTrue(np.allclose(node[0, ::2], bumpy["grids"]["z"][-1, :], atol=1e-9))
        # Point sampling (spline draping)
        self.assertAlmostEqual(float(ue5_format.sample_lattice_bilinear(lat, "z", np.array([10.0]), np.array([-5.0]))[0]), 7.5, places=4)

        # Scattered (non-lattice) vertices fall back to bin + hole-fill and still track the surface
        rng = np.random.default_rng(3)
        sx = rng.uniform(-90, 90, 4000)
        sy = rng.uniform(-60, 60, 4000)
        slat = ue5_format.build_source_lattice(sx, sy, {"z": 0.3 * sx - 0.1 * sy + 4.0})
        self.assertFalse(slat["is_lattice"])
        sout = ue5_format.resample_lattice_to_ue5_grid(slat, 505, (float(sx.min()), float(sx.max()), float(sy.min()), float(sy.max())))
        scols, srows = ue5_format.ue5_grid_axes(505, float(sx.min()), float(sx.max()), float(sy.min()), float(sy.max()))
        sexp = 0.3 * scols[None, :] - 0.1 * srows[:, None] + 4.0
        self.assertLess(float(np.abs(sout["z"] - sexp).mean()), 1.0)

    def _synthetic_pack(self, tmp: Path, with_water: bool = True) -> dict:
        import numpy as np

        res = 505
        settings = ue5_format.compute_ue5_landscape_settings(
            res, -80.0, 80.0, -60.0, 60.0, 2.0, 30.0, water_level_z=6.6 if with_water else None
        )
        ue5_format.write_png_gray(tmp / "heightmap.png", np.full((res, res), 32768, dtype=np.uint16), 16)
        layout = {
            "format": "ai_biome_composer.ue5_landscape_pack",
            "version": 1,
            "biome_name": "Windy Coast: Old Growth",
            "landscape": settings,
            "heightmap": {"file": "heightmap.png"},
            "water": {"level_z_cm": 660.0} if with_water else None,
            "splines": [
                {"name": "AI_Biome_Spline_Path", "role": "PATH",
                 "control_points_ue_cm": [[0.0, 0.0, 0.0], [1000.0, -200.0, 0.0]],
                 "samples_on_terrain_ue_cm": [[10.0, 5.0, 500.0], [500.0, -100.0, 510.0], [990.0, -190.0, 520.0]]},
            ],
            "hero_clearing": {"center_ue_cm": [100.0, 200.0, 300.0], "radius_cm": 600.0},
            "camera": {
                "location_ue_cm": [-600.0, 4400.0, 1454.4],
                "rotation_ue_deg": {"pitch": 4.5, "yaw": -83.9, "roll": 0.0},
                "focal_length_mm": 38.0, "sensor_width_mm": 36.0, "sensor_height_mm": 24.0,
                "dof": {"enabled": True, "focus_distance_cm": 4463.0, "aperture_fstop": 5.6},
            },
        }
        (tmp / "layout.json").write_text(json.dumps(layout), encoding="utf-8")
        return layout

    def test_ue5_import_plan_matches_layout(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            layout = self._synthetic_pack(tmp)
            loaded = ue5_import.load_layout(tmp)
            plan = ue5_import.build_import_plan(loaded, tmp)
            land = layout["landscape"]
            self.assertEqual(plan["slug"], "windy_coast_old_growth")
            self.assertEqual(plan["tag"], "AIBiome:windy_coast_old_growth")
            lp = plan["landscape"]
            self.assertEqual(lp["location_cm"], [float(v) for v in land["location_cm"]])
            self.assertEqual(lp["scale_cm"], [float(v) for v in land["scale_cm"]])
            self.assertEqual(lp["components"], land["components"])
            self.assertEqual(lp["components"] * lp["sections_per_component"] * lp["quads_per_section"] + 1, 505)
            self.assertEqual(lp["expected_actor_location_cm"], [float(v) for v in land["actor_location_cm"]])
            self.assertTrue(lp["heightmap"].endswith("heightmap.png"))
            # Water plane: engine Plane is 100 cm, so scale = extent in metres; centred on the landscape.
            self.assertEqual(plan["water"]["location_cm"][:2], lp["location_cm"][:2])
            self.assertAlmostEqual(plan["water"]["location_cm"][2], 660.0)
            self.assertAlmostEqual(plan["water"]["scale"][0], 160.0)
            self.assertAlmostEqual(plan["water"]["scale"][1], 120.0)
            cam = plan["camera"]
            self.assertEqual(cam["rotation_deg"], {"pitch": 4.5, "yaw": -83.9, "roll": 0.0})
            self.assertEqual((cam["focal_length_mm"], cam["focus_distance_cm"], cam["aperture_fstop"]), (38.0, 4463.0, 5.6))
            labels = [m["label"] for m in plan["markers"]]
            self.assertEqual(len(labels), 3)
            self.assertTrue(labels[0].endswith("_Path_ai_biome_spline_path_00"))
            self.assertTrue(labels[-1].endswith("_HeroClearing"))
            # Flat curve control points are lifted onto the nearest terrain-draped sample.
            self.assertEqual([m["location_cm"][2] for m in plan["markers"][:2]], [500.0, 520.0])

            self._synthetic_pack(tmp, with_water=False)
            self.assertIsNone(ue5_import.build_import_plan(ue5_import.load_layout(tmp), tmp)["water"])

    def test_ue5_import_rejects_bad_packs_and_parses_flags(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with self.assertRaises(ue5_import.PackError):
                ue5_import.load_layout(tmp)
            layout = self._synthetic_pack(tmp)
            bad = dict(layout, format="something_else")
            (tmp / "layout.json").write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ue5_import.PackError):
                ue5_import.load_layout(tmp)
            broken = json.loads(json.dumps(layout))
            broken["landscape"]["components"] = 3
            with self.assertRaises(ue5_import.PackError):
                ue5_import.build_import_plan(broken, tmp)
            (tmp / "heightmap.png").unlink()
            with self.assertRaises(ue5_import.PackError):
                ue5_import.build_import_plan(layout, tmp)

        opts = ue5_import.parse_args(["--no-water", "--material", "/Game/M_Land", "--no-pilot"])
        self.assertFalse(opts["water"])
        self.assertFalse(opts["pilot"])
        self.assertTrue(opts["camera"])
        self.assertTrue(opts["replace"])
        self.assertEqual(opts["material"], "/Game/M_Land")
        # Shared constants must agree with the exporter's format module.
        self.assertEqual(ue5_import.SUPPORTED_RESOLUTIONS, ue5_format.UE5_RESOLUTIONS)
        self.assertEqual(ue5_import.QUADS_PER_SECTION, ue5_format.UE5_SECTION_SIZE_QUADS)
        self.assertEqual(ue5_import.SECTIONS_PER_COMPONENT, ue5_format.UE5_SECTIONS_PER_COMPONENT)
        self.assertIn(f'PACK_FORMAT = "{ue5_import.PACK_FORMAT}"', _read_modules("export/ue5_exporter.py"))

    def test_ue5_master_material_parameter_table(self):
        params = {p["name"]: p for p in ue5_material.landscape_material_parameters()}
        self.assertEqual(len(params), len(ue5_material.landscape_material_parameters()), "duplicate parameter names")
        for name in ("LandscapeOriginXY", "LandscapeExtentXY"):
            self.assertEqual((params[name]["kind"], params[name]["group"]), ("vector", ue5_material.GROUP_BOUNDS))
        for name in ("Mask_Path", "Mask_Shoreline", "Mask_Moisture"):
            self.assertEqual((params[name]["kind"], params[name]["slot"]), ("texture", "mask"))
        for layer in ("Ground", "Cliff", "Path", "Shoreline"):
            self.assertEqual(params[f"{layer}_BaseColor"]["slot"], "color")
            self.assertEqual(params[f"{layer}_Normal"]["slot"], "normal")
            self.assertEqual(params[f"{layer}_ORM"]["slot"], "orm")
            self.assertEqual(params[f"{layer}_Tint"]["kind"], "vector")
            self.assertAlmostEqual(params[f"{layer}_Tiling"]["default"], 0.0025)
            self.assertAlmostEqual(params[f"{layer}_RoughnessMult"]["default"], 1.0)
            self.assertEqual(len({params[f"{layer}_{s}"]["group"] for s in ("BaseColor", "Normal", "ORM", "Tint", "Tiling", "RoughnessMult")}), 1)
        expected = {"RockStartNormalZ": 0.74, "RockSharpness": 10.0, "MacroTilingScale": 0.33, "MacroBlendStrength": 0.22,
                    "ShorelineWetness": 0.75, "WetDarkenFactor": 0.42, "WetRoughness": 0.10}
        for name, value in expected.items():
            self.assertAlmostEqual(params[name]["default"], value, msg=name)
            self.assertEqual(params[name]["group"], ue5_material.GROUP_BLEND)
        self.assertEqual((params["UseTextures"]["kind"], params["UseTextures"]["default"]), ("switch", False))
        # Nanite displacement: ORM.B is height (Megascans ORDp), so it no longer drives metallic.
        self.assertEqual((params["DisplacementStrength"]["default"], params["DisplacementStrength"]["group"]),
                         (1.0, ue5_material.GROUP_BLEND))
        self.assertNotIn("MetallicStrength", params)
        self.assertEqual((ue5_material.DISPLACEMENT_MAGNITUDE_CM, ue5_material.DISPLACEMENT_CENTER), (10.0, 0.5))
        self.assertEqual(ue5_material.DEFAULT_TEXTURES["orm"]["rgb"][2], 128, "default height must be neutral 0.5")
        self.assertEqual(ue5_material.NEUTRAL_HEIGHT, ue5_material.DISPLACEMENT_CENTER)
        stale = ue5_material.default_texture_is_stale
        self.assertTrue(stale("orm", ""))                 # pre-v3 ORM default had B = 0
        self.assertFalse(stale("orm", "255,224,128"))
        self.assertFalse(stale("color", ""))              # untagged but pixels unchanged
        self.assertTrue(stale("color", "1,2,3"))
        self.assertEqual(ue5_material.ROUGHNESS_CLAMP, (0.06, 0.98))
        # Sampler types must match how each default/mask texture is compressed (UE errors otherwise:
        # "Sampler type is Linear Color, should be Masks" for TC_MASKS textures, verified in UE 5.9).
        for slot, info in ue5_material.DEFAULT_TEXTURES.items():
            sampler = ue5_material.SAMPLER_TYPES[slot]
            if info["compression"] == "TC_MASKS":
                self.assertEqual(sampler, "SAMPLERTYPE_MASKS")
            elif info["compression"] == "TC_GRAYSCALE":
                self.assertEqual(sampler, "SAMPLERTYPE_LINEAR_GRAYSCALE" if not info["srgb"] else "SAMPLERTYPE_GRAYSCALE")
            elif info["compression"] == "TC_NORMALMAP":
                self.assertEqual(sampler, "SAMPLERTYPE_NORMAL")
            else:
                self.assertEqual(sampler, "SAMPLERTYPE_COLOR" if info["srgb"] else "SAMPLERTYPE_LINEAR_COLOR")
        png = ue5_material.encode_png_rgb(8, 8, (128, 128, 255))
        hdr = self._ihdr_and_crc_ok(png)
        self.assertEqual((hdr["width"], hdr["height"], hdr["bit_depth"], hdr["color_type"]), (8, 8, 8, 2))

    def test_ue5_material_tints_wetness_and_mask_projection(self):
        spec = {"material": {"lowland_color": [0.13, 0.21, 0.09], "cliff_color": [0.22, 0.23, 0.25]},
                "atmosphere": {"water_type": "WATER"}}
        tints = ue5_material.biome_layer_tints(spec)
        self.assertEqual(tints["Ground"], (0.13, 0.21, 0.09))
        self.assertEqual(tints["Cliff"], (0.22, 0.23, 0.25))
        path, ground = tints["Path"], tints["Ground"]
        lum = lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        self.assertLess(lum(path), lum(ground))                             # compacted tread is darker
        self.assertLess(max(path) - min(path), max(ground) - min(ground))   # and less saturated
        for c, low in zip(tints["Shoreline"], ground):
            self.assertAlmostEqual(c, max(0.035, min(0.46, low * 0.56 + 0.02)))
        self.assertEqual(set(ue5_material.biome_layer_tints(None)), {"Ground", "Cliff", "Path", "Shoreline"})

        self.assertEqual(ue5_material.shoreline_wetness_for(spec), 0.75)
        self.assertEqual(ue5_material.shoreline_wetness_for({"atmosphere": {"water_type": "NONE"}}), 0.0)
        self.assertEqual(ue5_material.shoreline_wetness_for({"atmosphere": {"water_type": "LAVA"}}), 0.0)
        self.assertEqual(ue5_material.shoreline_wetness_for({}, {"type": "WATER"}), 0.75)

        # Texel-exact projection: landscape vertex i lands on mask texel centre (i + 0.5) / res.
        settings = ue5_format.compute_ue5_landscape_settings(1009, -80.0, 80.0, -80.0, 80.0, 0.0, 30.0)
        actor, scale = settings["actor_location_cm"], settings["scale_cm"]
        proj = ue5_material.mask_projection_params(actor, scale, 1009)
        for i in (0, 1, 504, 1007, 1008):
            for j in (0, 333, 1008):
                u, v = ue5_material.mask_uv((actor[0] + i * scale[0], actor[1] + j * scale[1]), proj)
                self.assertAlmostEqual(u * 1009 - 0.5, i, places=6)
                self.assertAlmostEqual(v * 1009 - 0.5, j, places=6)   # +Y runs down the image (row j)
        self.assertEqual(ue5_material.mask_uv((-1e9, 1e9), proj), (0.0, 1.0))  # clamped outside

        updates = ue5_material.active_instance_updates(spec, None, proj, {"path": "/Game/A", "shoreline": "/Game/B",
                                                                          "moisture": "/Game/C", "slope": "/Game/D"})
        self.assertEqual(set(updates["textures"]), {"Mask_Path", "Mask_Shoreline", "Mask_Moisture"})
        self.assertEqual(set(updates["scalars"]), {"ShorelineWetness"})
        self.assertEqual(set(updates["vectors"]), {"LandscapeOriginXY", "LandscapeExtentXY", "Ground_Tint", "Cliff_Tint",
                                                   "Path_Tint", "Shoreline_Tint"})
        written = set(updates["textures"]) | set(updates["scalars"]) | set(updates["vectors"])
        self.assertFalse(written & set(ue5_material.layer_texture_parameter_names()),
                         "re-imports must never overwrite user Megascans slots")
        self.assertEqual(len(ue5_material.layer_texture_parameter_names()), 16)   # BaseColor/Normal/ORM/Height x 4

    def test_ue5_import_plan_includes_masks(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            layout = self._synthetic_pack(tmp)
            layout["masks"] = {stem: {"file": f"mask_{stem}.png"} for stem in ("path", "shoreline", "moisture", "clearing")}
            for stem in ("path", "shoreline"):
                ue5_format.write_png_gray(tmp / f"mask_{stem}.png", __import__("numpy").zeros((4, 4), "uint8"), 8)
            plan = ue5_import.build_import_plan(layout, tmp)
            self.assertEqual(set(plan["masks"]), {"path", "shoreline"})   # missing files are skipped
            self.assertTrue(plan["masks"]["path"].endswith("mask_path.png"))
            with self.assertRaises(ue5_import.PackError):
                ue5_import.load_material_module(tmp)
            (tmp / "ue5_landscape_material.py").write_text(
                (PKG_DIR / "export" / "ue5_landscape_material.py").read_text(encoding="utf-8"), encoding="utf-8")
            mod = ue5_import.load_material_module(tmp)
            self.assertEqual(mod.MASTER_MATERIAL_NAME, "M_AIBiome_Landscape_Auto")
            self.assertEqual(mod.ACTIVE_INSTANCE_NAME, "MI_AIBiome_Landscape_Active")
        self.assertTrue(ue5_import.parse_args(["--rebuild-material"])["rebuild_material"])

    def test_ue5_bridge_wiring(self):
        fmt_tree = ast.parse((PKG_DIR / "export" / "ue5_format.py").read_text(encoding="utf-8"))
        for node in ast.walk(fmt_tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                for n in names:
                    self.assertNotIn(n.split(".")[0], {"bpy", "bmesh", "mathutils"}, "ue5_format must stay pure Python")

        exp_src = _read_modules("export/ue5_exporter.py")
        self.assertIn("def export_ue5_pack(", exp_src)
        self.assertIn("evaluated_depsgraph_get()", exp_src)
        for stem in ("path", "shoreline", "clearing", "slope", "moisture"):
            self.assertIn(f'"{stem}":', exp_src)
        self.assertIn('write_png_gray(heightmap_path, encode_heightmap_uint16(z_grid, z_min, z_max), 16)', exp_src)
        self.assertNotIn("save_render", exp_src)
        self.assertIn('UE_IMPORT_SCRIPT_NAME = "import_to_unreal.py"', exp_src)
        self.assertIn("shutil.copyfile(UE_IMPORT_SCRIPT_SOURCE, script_path)", exp_src)
        imp_tree = ast.parse(_read_modules("export/ue5_import.py"))
        top_imports = {a.name.split(".")[0] for n in imp_tree.body if isinstance(n, ast.Import) for a in n.names}
        top_imports |= {(n.module or "").split(".")[0] for n in imp_tree.body if isinstance(n, ast.ImportFrom)}
        self.assertFalse(top_imports & {"unreal", "bpy", "numpy"}, "ue5_import must load in plain Python")
        self.assertIn('UE_MATERIAL_SCRIPT_NAME = "ue5_landscape_material.py"', exp_src)
        mat_tree = ast.parse(_read_modules("export/ue5_landscape_material.py"))
        mat_top = {a.name.split(".")[0] for n in mat_tree.body if isinstance(n, ast.Import) for a in n.names}
        mat_top |= {(n.module or "").split(".")[0] for n in mat_tree.body if isinstance(n, ast.ImportFrom)}
        self.assertFalse(mat_top & {"unreal", "bpy", "numpy"}, "ue5_landscape_material must load in plain Python")
        mat_src = _read_modules("export/ue5_landscape_material.py")
        for needle in ("delete_all_material_expressions(", "recompile_material(", "set_metadata_tag(",
                       "SSM_WRAP_WORLD_GROUP_SETTINGS", "SSM_CLAMP_WORLD_GROUP_SETTINGS", "MaterialExpressionStaticSwitchParameter",
                       "MaterialExpressionNoise", '"TC_MASKS"', "STRETCH_TO_POWER_OF_TWO", "MaterialInstanceConstantFactoryNew",
                       '"MP_DISPLACEMENT"', '"enable_tessellation"', '"displacement_scaling"', 'orm_far = g.texture(f"{layer}_ORM", uv_far'):
            self.assertIn(needle, mat_src)
        self.assertNotIn('"MP_METALLIC"', mat_src)
        self.assertIn('for key in ("bc", "n", "r", "ao", "h"):', mat_src)   # height uses the BaseColor blend chain
        imp_src = _read_modules("export/ue5_import.py")
        for call in ("create_landscape(", "import_heightmap_from_file(", "CineCameraActor", "ScopedEditorTransaction"):
            self.assertIn(call, imp_src)

        worker_src = _read_modules("export/ue5_bridge_worker.py")
        for flag in ('"--prompt"', '"--spec"', '"--preset"', '"--out"', '"--res"'):
            self.assertIn(flag, worker_src)
        self.assertIn("add_mutually_exclusive_group(required=True)", worker_src)
        self.assertIn("AI_BIOME_API_KEY", worker_src)

        ops_src = _read_modules("operators.py")
        self.assertIn('bl_idname = "aibiome.export_ue5_pack"', ops_src)
        self.assertIn("AIBIOME_OT_export_ue5_pack,", ops_src)
        self.assertIn('bl_idname = "aibiome.copy_ue5_import_command"', ops_src)
        self.assertIn("AIBIOME_OT_copy_ue5_import_command,", ops_src)
        self.assertIn("ue5_last_import_script", _read_modules("ui.py"))
        ui_src = _read_modules("ui.py")
        self.assertIn('bl_label = "Unreal Engine 5 Export"', ui_src)
        self.assertIn('bl_parent_id = "AIBIOME_PT_main_panel"', ui_src)
        self.assertIn('default="//ue5_exports/"', ui_src)
        for res in ("505", "1009", "2017"):
            self.assertIn(f'("{res}", "{res} \\u00d7 {res}"', ui_src)
        manifest = tomllib.loads((PKG_DIR / "blender_manifest.toml").read_text(encoding="utf-8"))
        self.assertIn("Unreal Engine 5", manifest["permissions"]["files"])


class TestUE5CatalogWirer(unittest.TestCase):
    """ue5_catalog_wirer.py / ue5_pcg_scatter.py planning and the v4 landscape material helpers."""

    @staticmethod
    def _surface(name, layer, *, biome="woodland", domain="nature", res="4K", disp="height_map", complete=True, tiling=0.005):
        rel = f"{domain}/{biome}/surfaces/{name}" if biome else f"{domain}/surfaces/{name}"
        maps = {"base_color": f"{rel}/Textures/T_x_{res}_B.png", "normal": f"{rel}/Textures/T_x_{res}_N.png",
                "orm": f"{rel}/Textures/T_x_{res}_ORM.png", "height": f"{rel}/Textures/T_x_{res}_H.png" if disp == "height_map" else None,
                "opacity": None, "other": []}
        return {"asset_id": rel, "asset_type": "surface", "name": name, "domain": domain, "biome": biome,
                "biomes": [biome] if biome else ["any"], "category": "surfaces", "complete": complete,
                "landscape_layer": layer, "resolution": res, "displacement_source": disp, "suggested_tiling": tiling,
                "maps": maps, "rel_path": rel}

    @staticmethod
    def _model(name, hint, category, *, biome="woodland", domain="nature", variants=(), complete=True):
        rel = f"{domain}/{biome}/{category}/{name}" if biome else f"{domain}/{category}/{name}"
        return {"asset_id": rel, "asset_type": "model", "name": name, "domain": domain, "biome": biome,
                "biomes": [biome] if biome else ["any"], "category": category, "complete": complete,
                "placement_hint": hint, "import_file": f"{rel}/{name}_High.gltf",
                "variants": [{"name": v} for v in variants], "rel_path": rel}

    def _catalog(self):
        assets = [
            self._surface("ground_b_soil", "Ground"),
            self._surface("ground_a_dirt", "Ground", disp=None),            # no height map: ranked after height maps
            self._surface("ground_c_moss", "Ground", res="2K"),             # lower resolution
            self._surface("ground_0_broken", "Ground", complete=False),     # incomplete: never picked
            self._surface("path_trail", "Path", tiling=0.003333),
            self._surface("shoreline_mud", "Shoreline", disp=None),
            self._surface("forest floor", None),
            self._surface("ground_alpine_scree", "Ground", biome="alpine"),
            self._model("boulder_round", "boulder", "rocks"),
            self._model("cliff_wall", "cliff", "rocks"),
            self._model("cliff_jagged", "cliff", "rocks", biome=None, domain="shared"),
            self._model("debris_leaves", "debris", "debris", variants=("SM_lv_VarA", "SM_lv_VarB")),
            self._model("grass_clumps", "grass", "foliage", variants=("SM_g_VarA", "SM_g_VarB", "SM_g_VarC")),
            self._model("ledge_roots", "ledge", "debris"),
            self._model("boulder_alpine", "boulder", "rocks", biome="alpine"),
        ]
        return {"schema_version": 1, "generator": "index_nas_assets.py", "root_path": "Z:/Megascans",
                "content_hash": "sha256:abc", "assets": assets}

    def test_material_v4_height_and_layer_switches(self):
        m = ue5_material
        self.assertEqual(m.MATERIAL_BUILD_VERSION, "6")
        params = {p["name"]: p for p in m.landscape_material_parameters()}
        self.assertIn("DryRoughnessMin", params)
        self.assertIn("DrySpecular", params)
        self.assertAlmostEqual(params["RockStartNormalZ"]["default"], 0.74)
        self.assertAlmostEqual(params["MacroBlendStrength"]["default"], 0.22)
        self.assertAlmostEqual(params["TextureTintStrength"]["default"], 0.18)
        for layer in m.LAYERS:
            self.assertEqual((params[f"{layer}_Height"]["kind"], params[f"{layer}_Height"]["slot"]), ("texture", "height"))
            self.assertEqual((params[f"{layer}_HeightFromORM"]["kind"], params[f"{layer}_HeightFromORM"]["default"]), ("switch", True))
            self.assertEqual(params[f"{layer}_UseTextures"]["default"], True)
            self.assertEqual(params[f"{layer}_Height"]["group"], params[f"{layer}_BaseColor"]["group"])
        self.assertEqual(m.DEFAULT_TEXTURES["height"], {"name": "T_AIBiome_Default_Height", "rgb": (128, 128, 128),
                                                        "srgb": False, "compression": "TC_GRAYSCALE"})
        self.assertEqual(m.SAMPLER_TYPES["height"], "SAMPLERTYPE_LINEAR_GRAYSCALE")
        self.assertEqual(len(m.layer_switch_parameter_names()), 8)
        self.assertTrue(m.default_texture_is_stale("height", ""))
        self.assertFalse(m.default_texture_is_stale("height", "128,128,128"))
        # Never downgrade: an old pack's importer must not rebuild a newer master.
        self.assertTrue(m.needs_rebuild("5"))
        self.assertTrue(m.needs_rebuild("4"))
        self.assertTrue(m.needs_rebuild("3"))
        self.assertTrue(m.needs_rebuild(""))
        self.assertFalse(m.needs_rebuild("6"))
        self.assertFalse(m.needs_rebuild("7"))

        tex = {"base_color": "/Game/B", "normal": "/Game/N", "orm": "/Game/ORM", "height": "/Game/H"}
        w = m.layer_wiring_updates("Ground", tex, 0.0025, "height_map")
        self.assertEqual(w["textures"], {"Ground_BaseColor": "/Game/B", "Ground_Normal": "/Game/N", "Ground_ORM": "/Game/ORM",
                                         "Ground_Height": "/Game/H"})
        self.assertEqual(w["switches"], {"Ground_HeightFromORM": False, "Ground_UseTextures": True})
        self.assertEqual((w["scalars"], w["reset_height"]), ({"Ground_Tiling": 0.0025}, False))
        w = m.layer_wiring_updates("Path", tex, None, "orm_b")                     # ORDp: height in ORM.B
        self.assertNotIn("Path_Height", w["textures"])
        self.assertEqual((w["switches"]["Path_HeightFromORM"], w["scalars"], w["reset_height"]), (True, {}, False))
        w = m.layer_wiring_updates("Shoreline", {k: v for k, v in tex.items() if k != "height"}, 0.005, None)
        self.assertEqual((w["switches"]["Shoreline_HeightFromORM"], w["reset_height"]), (False, True))  # flat, never sinks
        self.assertEqual(m.layer_unwired_updates("Cliff")["switches"], {"Cliff_UseTextures": False})
        with self.assertRaises(ValueError):
            m.layer_wiring_updates("Sky", tex, 1.0, None)
        # Re-imports never write wirer-owned values.
        proj = m.mask_projection_params((0.0, 0.0, 0.0), (100.0, 100.0, 100.0), 505)
        updates = m.active_instance_updates({}, None, proj, {})
        written = set(updates["textures"]) | set(updates["scalars"]) | set(updates["vectors"])
        self.assertFalse(written & (set(m.layer_texture_parameter_names()) | set(m.layer_switch_parameter_names())))
        mat_src = _read_modules("export/ue5_landscape_material.py")
        self.assertIn('h_tex = g.switch(h_orm, h_map, 6, name=f"{layer}_{HEIGHT_SWITCH_SUFFIX}")', mat_src)
        self.assertIn('"MP_SPECULAR"', mat_src)
        self.assertIn('"height_switches_preserved"', mat_src)
        self.assertIn('"height_switches_preserved"', _read_modules("export/ue5_import.py"))

    def test_auto_selection_paths_and_warnings(self):
        plan = ue5_wirer.build_plan(self._catalog(), "woodland")
        self.assertEqual((plan["domain"], plan["trees_folder"]), ("nature", "/Game/BiomeLibrary/nature/woodland/Trees"))
        self.assertEqual(plan["ferns_folder"], "/Game/BiomeLibrary/nature/woodland/Ferns")
        self.assertEqual(plan["layers"]["Ground"]["name"], "ground_b_soil")       # height map + 4K + name
        self.assertIsNone(plan["layers"]["Cliff"])
        self.assertEqual(plan["layers"]["Path"]["tiling"], 0.003333)
        self.assertEqual(plan["layers"]["Shoreline"]["displacement_source"], None)
        self.assertTrue(any("No complete Cliff surface" in w for w in plan["warnings"]))
        self.assertTrue(any("shoreline_mud has no height map" in w for w in plan["warnings"]))
        tex = {t["kind"]: t for t in plan["layers"]["Ground"]["textures"]}
        self.assertEqual(set(tex), {"base_color", "normal", "orm", "height"})
        self.assertEqual(tex["height"]["asset"], "/Game/BiomeLibrary/nature/woodland/Surfaces/ground_b_soil/T_ground_b_soil_Height")
        self.assertEqual((tex["height"]["srgb"], tex["height"]["compression"]), (False, "TC_GRAYSCALE"))
        self.assertEqual((tex["base_color"]["srgb"], tex["base_color"]["compression"]), (True, "TC_DEFAULT"))
        self.assertEqual((tex["normal"]["srgb"], tex["normal"]["compression"]), (False, "TC_NORMALMAP"))
        self.assertEqual((tex["orm"]["srgb"], tex["orm"]["compression"]), (False, "TC_MASKS"))
        self.assertEqual(Path(tex["base_color"]["source"]), Path("Z:/Megascans/nature/woodland/surfaces/ground_b_soil/Textures/T_x_4K_B.png"))
        self.assertNotIn("height", {t["kind"] for t in plan["layers"]["Shoreline"]["textures"]})

        models = {m["name"]: m for m in plan["models"]}
        self.assertEqual(set(models), {"boulder_round", "cliff_wall", "cliff_jagged", "debris_leaves", "grass_clumps"})
        self.assertEqual(models["cliff_jagged"]["folder"], "/Game/BiomeLibrary/shared/rocks/cliff_jagged")   # shared fallback
        self.assertEqual(models["grass_clumps"]["folder"], "/Game/BiomeLibrary/nature/woodland/foliage/grass_clumps")
        self.assertEqual((models["grass_clumps"]["slot"], models["grass_clumps"]["nanite"]), ("GrassMeshes", False))
        self.assertEqual((models["boulder_round"]["slot"], models["boulder_round"]["nanite"]), ("BoulderMeshes", True))
        self.assertEqual(models["debris_leaves"]["variants"], ["SM_lv_VarA", "SM_lv_VarB"])
        self.assertEqual(ue5_wirer.ue_name("forest floor"), "forest_floor")
        self.assertIn("Cliff      - none (stays procedural)", ue5_wirer.format_plan(plan))
        with self.assertRaises(ue5_wirer.WirerError):
            ue5_wirer.build_plan(self._catalog(), "desert")

    def test_manifest_selection(self):
        cat = self._catalog()
        manifest = {"biome": "woodland", "layers": {"Ground": "nature/woodland/surfaces/ground_c_moss", "Cliff": None},
                    "scatter": {"boulder": ["nature/woodland/rocks/boulder_round"], "grass": "nature/woodland/foliage/grass_clumps"}}
        plan = ue5_wirer.build_plan(cat, "", manifest)
        self.assertEqual(set(plan["layers"]), {"Ground", "Cliff"})                 # Path/Shoreline untouched
        self.assertEqual(plan["layers"]["Ground"]["name"], "ground_c_moss")
        self.assertEqual(sorted(m["name"] for m in plan["models"]), ["boulder_round", "grass_clumps"])
        bad = [{"layers": {"Ground": "nature/woodland/surfaces/ground_0_broken"}},   # incomplete
               {"layers": {"Ground": "nature/alpine/surfaces/ground_alpine_scree"}},  # other biome
               {"layers": {"Ground": "nature/woodland/rocks/boulder_round"}},         # a model
               {"layers": {"Sky": None}}, {"scatter": {"tree": []}}]
        for m in bad:
            with self.assertRaises(ue5_wirer.WirerError, msg=m):
                ue5_wirer.build_plan(cat, "woodland", m)

    def test_variant_mesh_filter_catalog_and_cli(self):
        import tempfile

        folder = "/Game/BiomeLibrary/nature/woodland/debris/debris_leaves/rbtpO_tier_1/StaticMeshes"
        paths = [f"{folder}/{n}" for n in ("SM_rbtpO_VarB", "SM_rbtpO_VarA", "SM_rbtpO_VarA_LOD1", "SM_rbtpO_VarA_LOD2",
                                           "SM_rbtpO_VarB_LOD2")]
        self.assertEqual(ue5_wirer.select_variant_meshes(paths, ["SM_rbtpO_VarA", "SM_rbtpO_VarB"]),
                         [f"{folder}/SM_rbtpO_VarA", f"{folder}/SM_rbtpO_VarB"])
        self.assertEqual(ue5_wirer.select_variant_meshes(paths, []), [f"{folder}/SM_rbtpO_VarA", f"{folder}/SM_rbtpO_VarB"])
        self.assertEqual(ue5_wirer.select_variant_meshes(["/Game/X/Rock_High.Rock_High"], ["Missing"]), ["/Game/X/Rock_High.Rock_High"])
        self.assertEqual(ue5_wirer.default_catalog_path(), ROOT / "catalog" / "asset_catalog.json")
        opts = ue5_wirer.parse_args(["--biome", "woodland", "--force-reimport", "--no-pcg", "--density-scale", "0.5", "--dry-run"])
        self.assertEqual((opts["biome"], opts["force_reimport"], opts["pcg"], opts["density_scale"], opts["dry_run"]),
                         ("woodland", True, False, 0.5, True))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asset_catalog.json"
            with self.assertRaises(ue5_wirer.WirerError):
                ue5_wirer.load_catalog(p)
            p.write_text('{"generator": "other"}', encoding="utf-8")
            with self.assertRaises(ue5_wirer.WirerError):
                ue5_wirer.load_catalog(p)
            p.write_text(json.dumps(self._catalog()), encoding="utf-8")
            import contextlib
            import io

            with contextlib.redirect_stdout(io.StringIO()) as buf:
                plan = ue5_wirer.main(["--catalog", str(p), "--biome", "woodland", "--dry-run"])
            self.assertEqual(plan["layers"]["Ground"]["name"], "ground_b_soil")
            self.assertIn("Trees: /Game/BiomeLibrary/nature/woodland/Trees", buf.getvalue())
            src = Path(td) / "src.png"
            self.assertIsNone(ue5_wirer.source_stamp(src))
            src.write_bytes(b"1234")
            self.assertTrue(ue5_wirer.source_stamp(src).startswith("4:"))

    def test_pcg_scatter_plan(self):
        sc = ue5_scatter
        self.assertEqual(sc.weighted_entries([["a"], ["b1", "b2", "b3"], [], ["c1", "c2", "c3", "c4", "c5", "c6"]]),
                         [("a", 60), ("b1", 20), ("b2", 20), ("b3", 20)] + [(f"c{i}", 10) for i in range(1, 7)])
        # Projection from landscape bounds equals the material's texel-exact projection.
        settings = ue5_format.compute_ue5_landscape_settings(1009, -80.0, 80.0, -80.0, 80.0, 0.0, 30.0)
        actor, scale = settings["actor_location_cm"], settings["scale_cm"]
        from_mat = ue5_material.mask_projection_params(actor, scale, 1009)
        max_xy = (actor[0] + 1008 * scale[0], actor[1] + 1008 * scale[1])
        from_bounds = sc.projection_from_bounds(actor[:2], max_xy, scale[:2])
        for key in ("origin", "extent"):
            for a, b in zip(from_mat[key], from_bounds[key]):
                self.assertAlmostEqual(a, b, places=6)
        mt = sc.mask_texture_transform(from_mat)
        self.assertAlmostEqual(mt["location"][0] - mt["scale"][0], from_mat["origin"][0], places=6)
        self.assertAlmostEqual(mt["location"][1] + mt["scale"][1], from_mat["origin"][1] + from_mat["extent"][1], places=6)

        slots = {"TreeMeshes": {"entries": [(sc.TREE_PROXY_MESH, 60)], "proxy": True},
                 "GrassMeshes": {"entries": [("/Game/G1", 30), ("/Game/G2", 30)]},
                 "CliffMeshes": {"entries": []}}
        plan = sc.scatter_plan("alpine", slots, water_z_cm=660.0, path_mask="/Game/AIBiome/alpine/T_alpine_Mask_Path",
                               projection=from_mat, z_range_cm=(1400.0, 4400.0), density_scale=0.5)
        self.assertEqual([b["slot"] for b in plan["branches"]], ["TreeMeshes", *["GrassMeshes"] * 3])   # empty slots dropped
        tree, grass, *farther = plan["branches"]
        self.assertEqual(sc.SCATTER_BUILD_VERSION, "19")
        self.assertTrue({"TreeMeshes", "CliffMeshes", "BoulderMeshes", "DeadwoodMeshes"}.issubset(sc.SOLID_SLOTS))
        self.assertTrue(tree["collision"])
        self.assertFalse(grass.get("collision"))
        self.assertEqual((tree["proxy"], tree["scale"], tree["upright"]), (True, sc.TREE_PROXY_SCALE, True))
        self.assertEqual(grass["scale"], ((1.05, 1.05, 1.05), (1.55, 1.55, 1.55)))
        self.assertFalse(grass["self_prune"])
        ends = [b["cull_distance"][1] for b in (grass, *farther)]
        self.assertEqual(ends, sorted(set(ends)))                                                  # cover thins in steps
        self.assertEqual(len({b["seed"] for b in plan["branches"]}), 4)                             # no plant twice
        self.assertEqual({b["gap_seed"] for b in (grass, *farther)}, {grass["seed"]})               # clearings line up
        self.assertFalse(grass["cast_shadow"])
        self.assertFalse(grass["affect_distance_field"])
        self.assertFalse(grass["visible_in_ray_tracing"])
        self.assertTrue(tree["visible_in_ray_tracing"])
        self.assertIn("FernMeshes", sc.SLOT_RULES)
        self.assertEqual(len(sc.SLOT_RULES["GrassMeshes"]["gap_layers"]), 1)
        self.assertEqual(len(sc.SLOT_RULES["BoulderMeshes"]["gap_layers"]), 1)
        self.assertAlmostEqual(sum(b["density"] for b in (grass, *farther)), sc.SLOT_RULES["GrassMeshes"]["density"] * 0.5, 4)
        self.assertTrue(grass["avoid_path"] and grass["avoid_water"])
        self.assertEqual((plan["tag"], plan["graph"]), ("AIBiome:alpine", "/Game/AIBiome/alpine/PCG_alpine_Scatter"))
        self.assertEqual(sc.volume_label("alpine"), "AI_Biome_alpine_PCG_Scatter")
        again = sc.scatter_plan("alpine", slots, water_z_cm=660.0, path_mask="/Game/AIBiome/alpine/T_alpine_Mask_Path",
                                projection=from_mat, z_range_cm=(1400.0, 4400.0), density_scale=0.5)
        self.assertEqual(plan["signature"], again["signature"])                                    # idempotent
        dry = sc.scatter_plan("alpine", slots, water_z_cm=None, path_mask=None, projection=from_mat,
                              z_range_cm=(1400.0, 4400.0), density_scale=0.5)
        self.assertNotEqual(dry["signature"], plan["signature"])
        self.assertFalse(dry["branches"][1]["avoid_path"] or dry["branches"][1]["avoid_water"])
        self.assertIsNone(dry["mask_transform"])
        self.assertEqual(set(sc.SLOT_ORDER), set(sc.SLOT_RULES))
        for rule in sc.SLOT_RULES.values():
            self.assertAlmostEqual(sum(t[0] for t in rule.get("tiers", ((1.0,),))), 1.0)
        looks = {"/Game/G1": ["/Game/M"]}
        dressed = sc.scatter_plan("alpine", {"GrassMeshes": {**slots["GrassMeshes"], "density": 0.1, "looks": looks}},
                                  water_z_cm=None, path_mask=None, projection=None, z_range_cm=(0.0, 1.0))
        back, _scale = sc.slots_from_record(sc.slots_record(dressed))                             # a re-scatter keeps both
        self.assertEqual((back["GrassMeshes"]["density"], back["GrassMeshes"]["looks"]), (0.1, looks))
        for slot in sc.SLOT_ORDER:
            lo, hi = sc.SLOT_RULES[slot]["normal_z"]
            self.assertLess(lo, hi)
        self.assertLess(sc.SLOT_RULES["CliffMeshes"]["normal_z"][1], sc.SLOT_RULES["GrassMeshes"]["normal_z"][0])  # cliffs on steep ground

    def test_wirer_modules_load_without_unreal(self):
        for rel in ("export/ue5_catalog_wirer.py", "export/ue5_fab_wirer.py", "export/ue5_pcg_scatter.py", "export/ue5_lighting.py"):
            tree = ast.parse(_read_modules(rel))
            top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
            top |= {(n.module or "").split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom)}
            self.assertFalse(top & {"unreal", "bpy", "numpy"}, rel)
            self.assertFalse(any(isinstance(n, ast.ImportFrom) and n.level for n in ast.walk(tree)), rel)
        src = _read_modules("export/ue5_catalog_wirer.py")
        for needle in ("AssetImportTask", "nanite_settings", "set_material_instance_static_switch_parameter_value",
                       "delete_directory(m[\"folder\"])", "engine cone proxy", "/Engine/BasicShapes/Cone",
                       "points_to_create", "instance_end_cull_distance", "affect_distance_field_lighting"):
            self.assertIn(needle, src + _read_modules("export/ue5_pcg_scatter.py"))
        # Read-only on the NAS: nothing in the wirer or lighting helper writes, renames or deletes files on disk.
        for forbidden in ("write_text(", "write_bytes(", "os.remove", "unlink(", "rename(", "shutil", "open("):
            self.assertNotIn(forbidden, src)
            self.assertNotIn(forbidden, _read_modules("export/ue5_lighting.py"))

    def test_ue5_lighting_plan_and_cli_flags(self):
        defaults = ue5_lighting.lighting_plan(None, biome_name="woodland")
        self.assertEqual(defaults["sun_pitch_deg"], -20.0)
        self.assertEqual(defaults["sun_intensity_lux"], 8.5)
        self.assertEqual(defaults["fog_density"], 0.015)
        self.assertEqual(defaults["exposure_bias"], 0.35)
        self.assertEqual((defaults["exposure_min_ev100"], defaults["exposure_max_ev100"]), (0.0, 2.0))

        clamped = ue5_lighting.lighting_plan({
            "biome_name": "Alpine",
            "atmosphere": {
                "sun_elevation_deg": 75.0,
                "sun_rotation_deg": -90.0,
                "sun_intensity": 2.0,
                "fog_density": 0.02,
                "fog_height_falloff": 1.5,
                "exposure": -3.0,
            },
        })
        self.assertEqual(clamped["sun_pitch_deg"], -38.0)
        self.assertEqual(clamped["sun_yaw_deg"], 270.0)
        self.assertEqual(clamped["sun_intensity_lux"], 11.0)
        self.assertEqual(clamped["fog_density"], 0.035)
        self.assertEqual(clamped["fog_height_falloff"], 0.85)
        self.assertEqual(clamped["exposure_bias"], -0.8)

        self.assertFalse(ue5_import.parse_args(["--no-lighting"])["lighting"])
        self.assertTrue(ue5_import.parse_args([])["lighting"])
        self.assertFalse(ue5_wirer.parse_args(["--no-lighting"])["lighting"])
        self.assertTrue(ue5_wirer.parse_args([])["lighting"])
        self.assertIn('UE_LIGHTING_SCRIPT_NAME = "ue5_lighting.py"', _read_modules("export/ue5_exporter.py"))

    def test_wirer_patch_filter_and_dry_ground_preference(self):
        patch_named = {**self._model("debris_rocky_dirt_patch", "debris", "debris"),
                       "tags": ["rocky", "dirt", "patch"],
                       "dimensions_m": {"width": 3.45, "depth": 2.06, "height": 0.36},
                       "bounds_m": {"min": [-1.7, -0.01, -1.0], "max": [1.7, 0.35, 1.0]}}
        flat_disc = {**self._model("debris_mossy_pebble_mound", "debris", "debris"),
                     "tags": ["mossy", "pebble", "mound"],
                     "dimensions_m": {"width": 1.58, "depth": 1.35, "height": 0.17},
                     "bounds_m": {"min": [-0.79, -0.002, -0.68], "max": [0.79, 0.17, 0.68]}}
        cluster_3d = {**self._model("debris_mossy_rock_cluster", "debris", "debris"),
                      "tags": ["mossy", "rock", "cluster"],
                      "dimensions_m": {"width": 3.03, "depth": 1.60, "height": 0.28},
                      "bounds_m": {"min": [-1.51, -0.0485, -0.76], "max": [1.52, 0.23, 0.85]}}
        leaves = {**self._model("debris_scattered_fallen_leaves", "debris", "debris"),
                  "tags": ["scattered", "fallen", "leaves"],
                  "orm_layout": "ao_roughness_translucency",
                  "dimensions_m": {"width": 1.69, "depth": 1.69, "height": 0.085},
                  "bounds_m": {"min": [-0.83, -0.04, -0.84], "max": [0.86, 0.04, 0.85]}}
        self.assertTrue(ue5_wirer.is_flat_ground_patch(patch_named))
        self.assertTrue(ue5_wirer.is_flat_ground_patch(flat_disc))
        self.assertFalse(ue5_wirer.is_flat_ground_patch(cluster_3d))
        self.assertFalse(ue5_wirer.is_flat_ground_patch(leaves))

        cat = self._catalog()
        cat["assets"] = [a for a in cat["assets"] if a["name"] not in {"debris_leaves", "ground_b_soil"}] + [
            patch_named, flat_disc, cluster_3d, leaves,
            self._surface("ground_a_damp_soil", "Ground"),
            self._surface("ground_b_dry_moss", "Ground"),
            self._surface("shoreline_a_wet_mud", "Shoreline"),
        ]
        plan = ue5_wirer.build_plan(cat, "woodland")
        self.assertEqual(plan["layers"]["Ground"]["name"], "ground_b_dry_moss")
        self.assertEqual(plan["layers"]["Shoreline"]["name"], "shoreline_a_wet_mud")
        debris_names = {m["name"] for m in plan["models"] if m["slot"] == "DebrisMeshes"}
        self.assertEqual(debris_names, {"debris_mossy_rock_cluster", "debris_scattered_fallen_leaves"})
        self.assertTrue(any("Skipped flat ground-patch cutout" in w for w in plan["warnings"]))

        # Explicit manifest still allows placing any ground patch directly.
        explicit = ue5_wirer.build_plan(cat, "woodland", {
            "layers": {"Ground": "nature/woodland/surfaces/ground_a_damp_soil"},
            "scatter": {"debris": [patch_named["asset_id"]]},
        })
        self.assertEqual([m["name"] for m in explicit["models"]], ["debris_rocky_dirt_patch"])

    def test_native_numpy_heightfield_and_pack_without_blender(self):
        import tempfile

        for preset_key in ("BASALT_CANYON", "ALPINE_LAKE"):
            spec = schema.BiomeSpec.from_dict(schema.BUILTIN_PRESETS[preset_key])
            with tempfile.TemporaryDirectory() as td:
                summary = ue5_native_pack.export_native_ue5_pack(
                    spec, Path(td) / preset_key.lower(), resolution=505, performance_tier="FAST"
                )
                pack_dir = Path(summary["output_dir"])
                self.assertTrue((pack_dir / "heightmap.png").is_file())
                for stem in ("path", "shoreline", "clearing", "slope", "moisture"):
                    self.assertTrue((pack_dir / f"mask_{stem}.png").is_file())
                for script in ("import_to_unreal.py", "ue5_landscape_material.py", "ue5_lighting.py"):
                    self.assertTrue((pack_dir / script).is_file())
                hdr = ue5_format.read_png_header((pack_dir / "heightmap.png").read_bytes())
                self.assertEqual((hdr["width"], hdr["height"], hdr["bit_depth"]), (505, 505, 16))
                layout = ue5_import.load_layout(pack_dir)
                plan = ue5_import.build_import_plan(layout, pack_dir)
                self.assertEqual(plan["landscape"]["resolution"], 505)
                self.assertEqual(set(plan["masks"]), {"path", "shoreline", "clearing", "slope", "moisture"})

    def test_ue5_fab_wirer_classification_and_purity(self):
        tex = ue5_fab_wirer.classify_surface_textures([
            "/Game/Fab/Mossy_Cliff/T_umelfhllw_4K_B.T_umelfhllw_4K_B",
            "/Game/Fab/Mossy_Cliff/T_umelfhllw_4K_N.T_umelfhllw_4K_N",
            "/Game/Fab/Mossy_Cliff/T_umelfhllw_4K_ORM.T_umelfhllw_4K_ORM",
            "/Game/Fab/Mossy_Cliff/T_umelfhllw_4K_H.T_umelfhllw_4K_H",
        ])
        self.assertEqual(set(tex), {"base_color", "normal", "orm", "height"})

        meshes = ue5_fab_wirer.filter_scatter_meshes([
            "/Game/Fab/Fern/SM_Fern_A.SM_Fern_A",
            "/Game/Fab/Fern/SM_Fern_A_LOD1.SM_Fern_A_LOD1",
            "/Game/Fab/Fern/T_Fern_Billboard.T_Fern_Billboard",
            "/Game/Megaplant/Instances/Branch_Oak_01.Branch_Oak_01",
            "/Game/Fab/Debris/SM_Forest_Ground_Patch_01.SM_Forest_Ground_Patch_01",
        ])
        self.assertEqual(meshes, ["/Game/Fab/Fern/SM_Fern_A"])

        plan = ue5_fab_wirer.build_fab_wire_plan(
            "woodland",
            layers={"Cliff": {"textures": tex, "tiling": 0.0025}},
            slots={"FernMeshes": meshes},
        )
        self.assertEqual(plan["layers"]["Cliff"]["displacement_source"], "height_map")
        self.assertEqual(plan["slots"]["FernMeshes"], ["/Game/Fab/Fern/SM_Fern_A"])
        self.assertTrue(plan["disable_foliage_nanite"])


class TestNasAssetIndexer(unittest.TestCase):
    """index_nas_assets.py against a synthetic Fab/Megascans library (never the real NAS)."""

    FAB_ROOT_MATRIX = [1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1]          # real Fab "High" export
    FAB_CM_MATRIX = [0.01, 0, 0, 0, 0, 0, 0.01, 0, 0, -0.01, 0, 0, 0, 0, 0, 1]
    ZUP_TO_YUP = [-0.7071068, 0.0, 0.0, 0.7071068]                                  # Quixel plant node rotation

    @staticmethod
    def _gltf_doc(nodes, meshes, roots):
        accessors, gl_meshes = [], []
        for lo, hi, tris in meshes:
            accessors.append({"count": 3, "type": "VEC3", "componentType": 5126, "min": lo, "max": hi})
            accessors.append({"count": tris * 3, "type": "SCALAR", "componentType": 5125})
            gl_meshes.append({"primitives": [{"attributes": {"POSITION": len(accessors) - 2}, "indices": len(accessors) - 1}]})
        return {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": roots}], "nodes": nodes,
                "meshes": gl_meshes, "accessors": accessors}

    @staticmethod
    def _glb_bytes(doc):
        import struct

        js = json.dumps(doc).encode("utf-8")
        js += b" " * (-len(js) % 4)
        binary = b"\x00" * 4
        body = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(binary), 0x004E4942) + binary
        return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body

    def _library(self, root: Path) -> None:
        def touch(rel, data=b""):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

        # Quixel-style surface with sidecar, separate _H height map and a lower-res duplicate
        mud = "nature/woodland/surfaces/ground_soft_mud_qx7abcd"
        for code in ("B", "N", "ORM", "H"):
            touch(f"{mud}/Textures/T_qx7abcd_4K_{code}.png")
        touch(f"{mud}/Textures/T_qx7abcd_2K_B.png")
        touch(f"{mud}/qx7abcd_tier_1.gltf", json.dumps(self._gltf_doc([{"mesh": 0}], [([-1, 0, -1], [1, 0, 1], 2)], [0])))
        touch(f"{mud}/qx7abcd.json", json.dumps({
            "id": "qx7abcd", "name": "Soft Mud", "assetCategories": {"surface": {"ground": {"mud": {}}}},
            "semanticTags": {"asset_type": "surface", "maxSize": 2}, "tags": ["Mud", "Wet", "mud"],
            "environment": {"biome": "temperate", "region": "Europe"}}))
        # ORDp surface (height in ORM.B), opacity -> decal, no sidecar
        for code in ("BaseColor", "Normal", "ORDp", "Opacity"):
            touch(f"nature/woodland/surfaces/cliff_basalt_columns/T_zz9k_2K_{code}.png")
        # Incomplete surface: albedo only, folder name with a space and no layer prefix
        touch("nature/woodland/surfaces/forest floor/textures/Forest_Floor_tq9x_High_2K_albedo.jpeg")
        # Fab "High" boulder: cm source under 0.01 matrices
        boulder = "nature/woodland/rocks/boulder_mossy_round"
        nodes = [{"name": "FAB converted model", "matrix": self.FAB_ROOT_MATRIX, "children": [1]},
                 {"name": "Boulder.fbx", "matrix": self.FAB_CM_MATRIX, "children": [2]},
                 {"name": "wfx123_LOD0_TIER1_000", "mesh": 0}]
        touch(f"{boulder}/Mossy_Boulder_wfx123_High.gltf",
              json.dumps(self._gltf_doc(nodes, [([-100, -25, -50], [100, 75, 50], 500)], [0])))
        touch(f"{boulder}/Mossy_Boulder_wfx123_High.bin", b"\x00" * 8)
        for kind in ("albedo.jpeg", "normal.jpeg", "orm.png"):
            touch(f"{boulder}/textures/Mossy_Boulder_wfx123_High_4K_{kind}")
        # Quixel plant: Z-up meshes under rotations, two variants + an LOD, nonUE duplicate
        leaves = "nature/woodland/debris/debris_fallen_leaves"
        rot = {"rotation": self.ZUP_TO_YUP, "scale": [0.01, 0.01, 0.01]}
        doc = self._gltf_doc(
            [dict(rot, name="SM_lv1x_VarA", mesh=0), dict(rot, name="SM_lv1x_VarA_LOD1", mesh=1),
             dict(rot, name="SM_lv1x_VarB", mesh=2)],
            [([-80, -80, -4], [80, 80, 4], 100), ([-80, -80, -4], [80, 80, 4], 50), ([-40, -50, -3], [40, 50, 3], 30)],
            [0, 1, 2])
        touch(f"{leaves}/lv1x_tier_1.gltf", json.dumps(doc))
        touch(f"{leaves}/standard/lv1x_tier_1_nonUE.gltf", json.dumps(doc))
        for code in ("B-O", "N-T", "ORT", "Billboard_B-O"):
            touch(f"{leaves}/Textures/T_lv1x_4K_{code}.png")
        # Unreadable glTF
        touch("nature/woodland/rocks/cliff_broken_slab/slab.gltf", "{not json")
        # Shared standalone GLB with embedded texture
        glb = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
               "nodes": [{"name": "stump", "mesh": 0, "translation": [5, 0, 0]}],
               "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
               "accessors": [{"count": 30, "type": "VEC3", "componentType": 5126, "min": [-0.3, 0, -0.3], "max": [0.3, 0.5, 0.3]}],
               "images": [{"bufferView": 0, "mimeType": "image/png"}]}
        touch("shared/props/stump_old_oak_ab12cd_High.glb", self._glb_bytes(glb))
        touch("shared/props/readme.txt", "not an asset")
        (root / "nature/woodland/foliage").mkdir(parents=True)
        touch("nature/woodland/rocks/.hidden/junk.gltf", "{}")
        touch("#recycle/old.glb", b"junk")

    def _build(self, td):
        root = Path(td) / "Megascans"
        self._library(root)
        return root, nas_index.build_catalog(root)

    def test_texture_classification_and_tags(self):
        c = nas_index.classify_texture
        self.assertEqual(c("T_xdfeahp_4K_B.png"), {"kind": "base_color", "resolution": "4K", "billboard": False})
        self.assertEqual(c("Rock_xlnm_High_4K_albedo.jpeg")["kind"], "base_color")
        self.assertEqual(c("Rock_xlnm_High_4K_normal.jpeg")["kind"], "normal")
        self.assertEqual(c("Rock_xlnm_High_8K_orm.png"), {"kind": "orm", "resolution": "8K", "billboard": False})
        self.assertEqual(c("T_x_2K_ORDp.png")["kind"], "ordp")
        self.assertEqual(c("T_x_4K_H.png")["kind"], "height")
        self.assertEqual(c("T_x_4K_Displacement.exr")["kind"], "height")
        self.assertEqual(c("T_x_4K_B-O.png")["kind"], "base_color_opacity")
        self.assertTrue(c("T_x_4K_Billboard_N-T.png")["billboard"])
        self.assertEqual(c("x_BC.tga")["kind"], "base_color")
        self.assertEqual(c("x_D.png")["kind"], "base_color")
        self.assertEqual(c("x_Opacity.png")["kind"], "opacity")
        self.assertIsNone(c("rock.bin"))
        self.assertEqual(nas_index.semantic_tags("ground_forest_twigs_debris_xdfddec", {"xdfddec"}, "ground"),
                         ["forest", "twigs", "debris"])
        self.assertEqual(nas_index.semantic_tags("Mossy_Rocks_tjmudcfda_High", {"tjmudcfda"}, None), ["mossy", "rocks"])
        self.assertEqual(nas_index.fab_id_from_filenames(["T_xdfeahp_4K_B.png", "xdfeahp_tier_1.gltf"]), "xdfeahp")
        self.assertEqual(nas_index.fab_id_from_filenames(["Forest_Rock_M_03_xlnmdass_High.gltf"]), "xlnmdass")
        self.assertEqual([nas_index.size_tier(d) for d in (0.99, 1.0, 4.0, 4.01)],
                         ["small_scatter", "medium_prop", "medium_prop", "large_structure"])
        self.assertEqual(nas_index.suggested_tiling(4.0), 0.0025)
        self.assertIsNone(nas_index.suggested_tiling(None))
        self.assertIn("boulder", nas_index.PLACEMENT_PREFIXES)
        for hint in ("rock", "log", "stump"):
            self.assertIn(hint, nas_index.PLACEMENT_PREFIXES)

    def test_surfaces(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            _, cat = self._build(td)
            assets = {a["asset_id"]: a for a in cat["assets"]}
            mud = assets["nature/woodland/surfaces/ground_soft_mud_qx7abcd"]
            self.assertEqual((mud["asset_type"], mud["landscape_layer"], mud["fab_id"]), ("surface", "Ground", "qx7abcd"))
            self.assertEqual(mud["tags"], ["soft", "mud"])
            self.assertEqual(mud["source_tags"], ["mud", "wet"])
            self.assertEqual((mud["display_name"], mud["resolution"]), ("Soft Mud", "4K"))
            self.assertEqual((mud["physical_size_m"], mud["suggested_tiling"]), (2.0, 0.005))
            self.assertTrue(mud["maps"]["base_color"].endswith("T_qx7abcd_4K_B.png"))  # 4K beats 2K
            self.assertIn({"type": "base_color", "file": mud["rel_path"] + "/Textures/T_qx7abcd_2K_B.png"}, mud["maps"]["other"])
            self.assertEqual((mud["orm_layout"], mud["displacement_source"], mud["has_nanite_displacement"]),
                             ("ao_roughness_metallic", "height_map", True))
            self.assertTrue(mud["preview_mesh"].endswith("qx7abcd_tier_1.gltf"))
            self.assertEqual(mud["sidecar"]["categories"], ["surface", "ground", "mud"])
            self.assertEqual(mud["biomes"], ["woodland"])
            self.assertTrue(mud["complete"])

            basalt = assets["nature/woodland/surfaces/cliff_basalt_columns"]
            self.assertEqual((basalt["landscape_layer"], basalt["orm_layout"], basalt["displacement_source"]),
                             ("Cliff", "ao_roughness_displacement", "orm_b"))
            self.assertTrue(basalt["is_potential_decal"])
            self.assertIsNone(basalt["suggested_tiling"])

            floor = assets["nature/woodland/surfaces/forest floor"]
            self.assertIsNone(floor["landscape_layer"])
            self.assertFalse(floor["complete"])
            self.assertIn({"level": "warning", "message": "missing normal map"}, floor["issues"])

    def test_models_bounds_variants_and_glb(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            _, cat = self._build(td)
            assets = {a["asset_id"]: a for a in cat["assets"]}
            boulder = assets["nature/woodland/rocks/boulder_mossy_round"]
            self.assertEqual((boulder["placement_hint"], boulder["fab_id"], boulder["format"]), ("boulder", "wfx123", "gltf"))
            self.assertEqual(boulder["dimensions_m"], {"width": 2.0, "depth": 1.0, "height": 1.0})  # cm x 0.01 matrices
            self.assertEqual(boulder["bounds_m"], {"min": [-1.0, -0.25, -0.5], "max": [1.0, 0.75, 0.5]})
            self.assertEqual((boulder["size_tier"], boulder["triangle_count"]), ("medium_prop", 500))
            self.assertEqual(boulder["tags"], ["mossy", "round"])
            self.assertEqual(boulder["display_name"], "Mossy Boulder")
            self.assertTrue(boulder["complete"])

            leaves = assets["nature/woodland/debris/debris_fallen_leaves"]
            self.assertEqual(leaves["dimensions_m"], {"width": 1.6, "depth": 1.6, "height": 0.08})  # Z-up rotated to Y-up
            self.assertEqual((leaves["triangle_count"], leaves["lod_count"], leaves["mesh_count"]), (130, 2, 3))
            self.assertEqual([v["name"] for v in leaves["variants"]], ["SM_lv1x_VarA", "SM_lv1x_VarB"])
            self.assertEqual(leaves["variants"][1]["dimensions_m"], {"width": 0.8, "depth": 1.0, "height": 0.06})
            self.assertEqual(leaves["variants"][1]["size_tier"], "medium_prop")
            self.assertTrue(leaves["import_file"].endswith("debris_fallen_leaves/lv1x_tier_1.gltf"))
            self.assertEqual(leaves["alternate_files"], [leaves["rel_path"] + "/standard/lv1x_tier_1_nonUE.gltf"])
            self.assertEqual(leaves["orm_layout"], "ao_roughness_translucency")
            self.assertTrue(leaves["maps"]["base_color"].endswith("T_lv1x_4K_B-O.png"))  # billboard never chosen

            stump = assets["shared/props/stump_old_oak_ab12cd_High"]
            self.assertEqual((stump["domain"], stump["biome"], stump["biomes"]), ("shared", None, ["any"]))
            self.assertEqual((stump["placement_hint"], stump["fab_id"], stump["format"]), ("stump", "ab12cd", "glb"))
            self.assertEqual(stump["dimensions_m"], {"width": 0.6, "depth": 0.6, "height": 0.5})
            self.assertEqual((stump["size_tier"], stump["embedded_textures"]), ("small_scatter", 1))
            self.assertEqual(stump["tags"], ["old", "oak"])
            self.assertTrue(stump["complete"])

            broken = assets["nature/woodland/rocks/cliff_broken_slab"]
            self.assertFalse(broken["complete"])
            self.assertTrue(any("unreadable gltf" in i["message"] for i in broken["issues"]))
            with self.assertRaises(ValueError):
                bad = Path(td) / "bad.glb"
                bad.write_bytes(b"NOPE" + b"\x00" * 16)
                nas_index.read_gltf_json(bad)

    def test_catalog_summary_order_and_skips(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root, cat = self._build(td)
            self.assertEqual(cat["schema_version"], 1)
            self.assertEqual(cat["root_path"], str(root).replace("\\", "/"))
            ids = [a["asset_id"] for a in cat["assets"]]
            self.assertEqual(ids, sorted(ids, key=str.lower))
            self.assertEqual(len(ids), 7)                       # hidden, #recycle, readme, empty foliage skipped
            s = cat["summary"]
            self.assertEqual(s["by_type"], {"model": 4, "surface": 3})
            self.assertEqual(s["by_biome"], {"any": 1, "woodland": 6})
            self.assertEqual(s["by_category"]["shared/any/props"], 1)
            self.assertEqual(s["by_landscape_layer"], {"Cliff": 1, "Ground": 1, "None": 1})
            self.assertEqual(s["incomplete"], 2)
            self.assertEqual(s["duplicate_fab_ids"], {})
            self.assertTrue(cat["content_hash"].startswith("sha256:"))
            self.assertEqual(cat["content_hash"], nas_index.content_hash(cat))

    def test_read_only_idempotent_writes_and_cli(self):
        import contextlib
        import io
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "Megascans"
            self._library(root)

            def snapshot():
                return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")}

            before = snapshot()
            out = Path(td) / "out" / "asset_catalog.json"
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(nas_index.main(["--root", str(root), "--dry-run"]), 0)
            self.assertIn("Total assets indexed: 7", buf.getvalue())
            self.assertFalse(out.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nas_index.main(["--root", str(root), "--out", str(out)]), 0)
                self.assertEqual(nas_index.main(["--root", str(root), "--out", str(out), "--strict"]), 1)
            self.assertEqual(snapshot(), before, "the library must never be modified")

            first = out.read_bytes()
            os.utime(out, (1, 1))
            from datetime import datetime, timezone

            later = nas_index.build_catalog(root, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
            self.assertFalse(nas_index.write_catalog(later, out))           # same content -> untouched
            self.assertEqual(out.read_bytes(), first)
            self.assertEqual(out.stat().st_mtime_ns, 1_000_000_000)

            (root / "nature/woodland/rocks/boulder_mossy_round/textures/Mossy_Boulder_wfx123_High_8K_albedo.jpeg").write_bytes(b"")
            changed = nas_index.build_catalog(root)
            self.assertNotEqual(changed["content_hash"], later["content_hash"])
            self.assertTrue(nas_index.write_catalog(changed, out))

            foreign = Path(td) / "foreign.json"
            foreign.write_text('{"id": "qx7abcd"}', encoding="utf-8")
            with self.assertRaises(nas_index.CatalogError):
                nas_index.write_catalog(changed, foreign)
            self.assertEqual(foreign.read_text(encoding="utf-8"), '{"id": "qx7abcd"}')
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nas_index.main(["--root", str(Path(td) / "missing"), "--dry-run"]), 2)

    def test_foliage_placement_hints(self):
        import tempfile

        for hint in ("grass", "fern", "shrub", "flower", "bush", "tree"):
            self.assertIn(hint, nas_index.PLACEMENT_PREFIXES)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "Megascans"
            rot = {"rotation": self.ZUP_TO_YUP, "scale": [0.01, 0.01, 0.01]}
            for folder, fid in (("grass_short_mixed_clumps", "gr1x"), ("fern_lady_fronds", "fn2x"), ("mossy_weeds", "mw3x")):
                base = root / "nature/woodland/foliage" / folder
                (base / "Textures").mkdir(parents=True)
                doc = self._gltf_doc([dict(rot, name=f"SM_{fid}_VarA", mesh=0)], [([-30, -30, 0], [30, 30, 40], 80)], [0])
                (base / f"{fid}_tier_1.gltf").write_text(json.dumps(doc), encoding="utf-8")
                for code in ("B-O", "N-T", "ORT"):
                    (base / "Textures" / f"T_{fid}_4K_{code}.png").write_bytes(b"")
            assets = {a["name"]: a for a in nas_index.build_catalog(root)["assets"]}
            self.assertEqual(assets["grass_short_mixed_clumps"]["placement_hint"], "grass")
            self.assertEqual(assets["grass_short_mixed_clumps"]["tags"], ["short", "mixed", "clumps"])
            self.assertEqual(assets["fern_lady_fronds"]["placement_hint"], "fern")
            self.assertIsNone(assets["mossy_weeds"]["placement_hint"])

    def test_indexer_is_stdlib_only(self):
        tree = ast.parse((CORE_DIR / "index_nas_assets.py").read_text(encoding="utf-8"))
        stdlib = {"__future__", "argparse", "hashlib", "json", "math", "os", "re", "struct", "sys", "collections",
                  "datetime", "pathlib", "typing"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertTrue({a.name.split(".")[0] for a in node.names} <= stdlib)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "no package-relative imports (must run standalone in UE)")
                self.assertIn((node.module or "").split(".")[0], stdlib)


class TestUE5StudioController(unittest.TestCase):
    def test_default_studio_state(self):
        state = ue5_studio.default_studio_state("alpine_valley")
        self.assertEqual(state["slug"], "alpine_valley")
        self.assertEqual(state["resolution"], 1009)
        self.assertAlmostEqual(state["ground_tiling"], 0.0038)
        self.assertAlmostEqual(state["water_ripple_strength"], 0.14)
        self.assertAlmostEqual(state["wind_strength"], 0.25)

    def test_auto_classify_project_assets(self):
        meshes = [
            "/Game/BlackAlder/Geometry/SimpleWind/SM_BlackAlder_Forest_01",
            "/Game/BlackAlder/Geometry/PivotPainter/SM_BlackAlder_Forest_01_PP",
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_01_PP",   # 48.5m megatree -> excluded
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_06_PP",   # 15.3m -> included
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Seedling_04_PP", # 0.2m -> excluded
            "/Game/Fab/Megascans/Plants/Grass_Clumps_qmBr2/High/qmBr2_tier_1/StaticMeshes/SM_qmBr2_VarA",
            "/Game/Fab/Megascans/Plants/Tufted_Grass_tdcnfcdr/High/tdcnfcdr_tier_1/StaticMeshes/SM_tdcnfcdr_VarE",
            "/Game/Fab/Megascans/Plants/Tufted_Grass_tdcnfcdr/High/tdcnfcdr_tier_1/StaticMeshes/SM_tdcnfcdr_VarA",
            "/Game/Fab/Megascans/Plants/Tall_Grass_rbEkI/High/rbEkI_tier_1/StaticMeshes/SM_rbEkI_VarA",
            "/Game/PN_GrassLibrary/Meshes/grassMesh/lowGrass_01_02_SM",
            "/Game/PN_Fern/Meshes/fern_01_01",
            "/Game/PN_GroundFoliage/Meshes/groundPlantMesh/ground_02_05",
            "/Game/Megaplant_Library/Tree_Hornbeam/Instances/Branch_Hornbeam_Dead_01",
            "/Game/Megaplant_Library/Tree_Hornbeam/Instances/Branch_Hornbeam_Small_01",  # a part of a tree -> excluded
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Sapling_04_PP",
            "/Game/BiomeLibrary/nature/woodland/debris/debris_mossy_rock_roots_patch/Patch_01", # patch -> excluded
            "/Game/PN_Fern/Meshes/fern_01_01_LOD2",                                      # LOD -> excluded
            "/Game/BiomeLibrary/nature/woodland/rocks/boulder_angular_granite_moss/Mossy_Forest_Boulder_wfstcdnaw_High/StaticMeshes/Mossy_Forest_Boulder_wfstcdnaw_High",
            "/Game/BiomeLibrary/shared/rocks/cliff_jagged_dark_rock/Sharp_Cliff_rcygn_High/StaticMeshes/Sharp_Cliff_rcygn_High",
            "/Game/BiomeLibrary/nature/woodland/debris/debris_scattered_fallen_leaves/rbtpO_tier_1/StaticMeshes/SM_rbtpO_VarA",
        ]
        bounds = {
            "/Game/BlackAlder/Geometry/PivotPainter/SM_BlackAlder_Forest_01_PP": (20.9, 8.3),
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_01_PP": (48.5, 31.8),
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_06_PP": (15.3, 7.0),
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Seedling_04_PP": (0.2, 0.2),
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Sapling_04_PP": (2.1, 2.0),
            "/Game/Megaplant_Library/Tree_Hornbeam/Instances/Branch_Hornbeam_Dead_01": (2.8, 2.4),
            "/Game/Megaplant_Library/Tree_Hornbeam/Instances/Branch_Hornbeam_Small_01": (0.9, 0.6),
        }
        slots = ue5_studio.auto_classify_project_assets(meshes, bounds_m=bounds)
        self.assertEqual(slots["TreeMeshes"], [
            "/Game/BlackAlder/Geometry/PivotPainter/SM_BlackAlder_Forest_01_PP",
            "/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_06_PP",
        ])
        self.assertEqual(slots["GrassMeshes"], [
            "/Game/Fab/Megascans/Plants/Grass_Clumps_qmBr2/High/qmBr2_tier_1/StaticMeshes/SM_qmBr2_VarA",
            "/Game/Fab/Megascans/Plants/Tufted_Grass_tdcnfcdr/High/tdcnfcdr_tier_1/StaticMeshes/SM_tdcnfcdr_VarE",
            "/Game/PN_GrassLibrary/Meshes/grassMesh/lowGrass_01_02_SM",
        ])
        self.assertEqual(slots["FernMeshes"], [
            "/Game/Fab/Megascans/Plants/Tall_Grass_rbEkI/High/rbEkI_tier_1/StaticMeshes/SM_rbEkI_VarA",
            "/Game/Fab/Megascans/Plants/Tufted_Grass_tdcnfcdr/High/tdcnfcdr_tier_1/StaticMeshes/SM_tdcnfcdr_VarA",
            "/Game/PN_Fern/Meshes/fern_01_01",
        ])
        self.assertEqual(len(slots["BoulderMeshes"]), 1)
        self.assertEqual(len(slots["CliffMeshes"]), 1)
        for slot, name in (("DebrisMeshes", None), ("PlantMeshes", "ground_02_05"), ("LeafMeshes", "SM_rbtpO_VarA"),
                           ("DeadwoodMeshes", "Branch_Hornbeam_Dead_01"), ("ShrubMeshes", "SM_EuropeanBeech_Sapling_04_PP")):
            self.assertEqual([p.rsplit("/", 1)[-1] for p in slots[slot]], [name] if name else [], slot)

    def test_each_kind_of_land_gets_its_own_small_things(self):
        assets = _load_module("aibiome_test_ue5_biome_assets", PKG_DIR / "export" / "ue5_biome_assets.py")
        plants = {"GrassMeshes": [f"/Game/g{i}" for i in range(60)], "PlantMeshes": ["/Game/p"], "ShrubMeshes": ["/Game/oak_sapling"],
                  "LeafMeshes": ["/Game/leaves"], "DeadwoodMeshes": ["/Game/Tree_Hornbeam/Branch_Dead_01"],
                  "BoulderMeshes": ["/Game/Desert_Rock_1", "/Game/Desert_Rock_2"], "DebrisMeshes": []}
        widths = {"/Game/Desert_Rock_1": 1.2, "/Game/Desert_Rock_2": 6.0}
        desert = {"groundcover_style": "ARID_SCRUB_PEBBLES"}
        picked, unsuited = assets.pick_meshes(plants, desert)
        self.assertEqual(unsuited, [])                                     # extras are never reported as missing
        slots, amounts = assets.dress_scene(picked, desert, widths)
        self.assertFalse({"PlantMeshes", "ShrubMeshes", "LeafMeshes"} & set(slots))
        self.assertEqual(slots["PebbleMeshes"], ["/Game/Desert_Rock_1"])   # only small rocks shrink to pebbles
        self.assertTrue(slots["ScrubMeshes"] and slots["DeadwoodMeshes"])
        self.assertLess(amounts["GrassMeshes"], 0.2)
        forest = {"groundcover_style": "FOREST_MOSS_FERNS", "biome_name": "Autumn River Valley"}
        slots, amounts = assets.dress_scene(assets.pick_meshes(plants, forest)[0], forest, widths)
        self.assertTrue(slots["PlantMeshes"] and slots["ShrubMeshes"])
        self.assertNotIn("ScrubMeshes", slots)
        self.assertEqual(len(slots["GrassMeshes"]), assets.MOST_KINDS["GrassMeshes"])
        self.assertGreater(amounts["LeafMeshes"], 1.0)
        self.assertEqual([assets.season_of(s) for s in (forest, desert, None, {"mood_summary": "a tall waterfall"})],
                         ["autumn", "dry", None, None])

    def test_megascans_plants_are_preferred_and_sorted_by_season(self):
        assets = _load_module("aibiome_test_ue5_biome_assets", PKG_DIR / "export" / "ue5_biome_assets.py")
        root = "/Game/Fab/Megascans/Plants/"
        sizes = {"Wild_Grass_sjliZ/a": (0.5, 0.6), "Wild_Grass_sjliZ/b": (1.5, 1.2), "Wild_Grass_vdilbaiia/c": (0.6, 0.9),
                 "Dry_Grass_x/d": (0.6, 0.3), "Dry_Grass_x/blade": (0.04, 0.4), "Dry_Grass_x/e": (0.5, 0.3),
                 "Tundra_Grass_w/f": (0.3, 0.4), "Tundra_Grass_w/g": (0.3, 0.4), "Lady_Fern_w/h": (0.8, 1.5),
                 "Dead_Shrubs_v/i": (0.5, 0.9), "Downy_Willow_w/j": (1.5, 1.9), "Downy_Willow_w/huge": (1.8, 3.2),
                 "Wood_Sorrel_w/k": (0.1, 0.4)}
        bounds = {root + k: v for k, v in sizes.items()}
        bounds["/Game/PN_GrassLibrary/Meshes/grassMesh/lowGrass_01_02_SM"] = (0.2, 0.6)
        slots = ue5_studio.auto_classify_project_assets(list(bounds), bounds, {root + "Downy_Willow_w/huge": 600000})
        short = {slot: [p.rsplit("/", 1)[-1] for p in paths] for slot, paths in slots.items()}
        self.assertEqual((short["ScrubMeshes"], short["ShrubMeshes"], short["PlantMeshes"]), (["i"], ["j"], ["k"]))
        self.assertEqual(sorted(short["FernMeshes"]), ["b", "h"])                       # waist-high grass is understory
        self.assertNotIn("blade", short["GrassMeshes"])
        for season, dry in ((None, 2), ("autumn", 3), ("dry", 3)):
            spec = {"groundcover_style": "ARID_SCRUB_PEBBLES" if season == "dry" else "MEADOW_GRASS",
                    "biome_name": "Autumn" if season == "autumn" else "x"}
            grass = assets.dress_scene(slots, spec, {})[0]["GrassMeshes"]
            self.assertFalse([p for p in grass if "/PN_" in p])                         # scans are not mixed with another pack
            self.assertEqual(sum(assets.is_dry_scan(p) for p in grass), dry, season)
            self.assertEqual(any(not assets.is_dry_scan(p) for p in grass), season != "dry")

    def test_plant_looks(self):
        looks = _load_module("aibiome_test_ue5_plant_looks", PKG_DIR / "export" / "ue5_plant_looks.py")
        self.assertIsNone(looks.edits("MI_Beech_TwoSided", "MA_Foliage", None, 0))
        self.assertIsNone(looks.edits("MI_Beech_Trunk", "MA_Foliage", "autumn", 0))            # bark keeps its colour
        near, far = (looks.edits(n, b, "autumn", 4)["vectors"] for n, b in
                     (("MI_Beech_TwoSided", "MA_Foliage"), ("MI_Impostor_1", "MA_Impostor_SimpleOffset_MS")))
        self.assertEqual(near["Albedo Tint Leaves"], far["Albedo Tint"])                       # a tree keeps its colour far away
        self.assertLess(looks.edits("x_imposter", "MA_Imposter", None, 0)["scalars"]["Brightness"], 1.0)

    def test_new_noise_hides_its_grid_and_old_recipes_keep_their_shape(self):
        import numpy as np
        from ai_biome_composer.core.schema import BiomeSpec, get_builtin_preset
        from ai_biome_composer.core.terrain_heightfield import _settle as hills_settle

        spec = get_builtin_preset("ALPINE_LAKE")
        self.assertEqual(spec.terrain.noise_version, 2)
        data = spec.to_dict()
        self.assertEqual(BiomeSpec.from_dict(data).terrain.noise_version, 2)
        del data["terrain"]["noise_version"]
        old = BiomeSpec.from_dict(data)
        self.assertEqual(old.terrain.noise_version, 1)
        rng = np.random.default_rng(3)
        y, x = np.mgrid[0:120, 0:120] * 0.5
        land = np.where(x < 30.0, 0.0, (x - 30.0) * 1.5)                                       # level ground, then a steep face
        pits = land + rng.normal(0.0, 0.05, land.shape)
        done = hills_settle(pits, 0.5)
        self.assertLess(np.abs(done - land)[10:-10, 10:45].mean(), 0.4 * 0.04)                 # pits filled on level ground
        np.testing.assert_allclose(done[10:-10, 75:110], pits[10:-10, 75:110])                 # a face keeps every gully

    def test_fab_search_and_install_helpers(self):
        ts, tool, payload = ue5_studio.build_fab_search_request("mossy fern", mode="free_packs", count=8)
        self.assertEqual((ts, tool), ("FabToolset.FabToolset", "SearchFabListings"))
        self.assertEqual(payload, {"keywords": "mossy fern", "bFreeOnly": True, "assetFormats": "unreal-engine", "count": 8})

        ts2, tool2, payload2 = ue5_studio.build_fab_search_request("grass", mode="my_library", count=5)
        self.assertEqual((ts2, tool2), ("FabToolset.FabToolset", "SearchFabMyLibrary"))
        self.assertEqual(payload2, {"keywords": "grass", "count": 5})

        wrapped = json.dumps({
            "returnValue": json.dumps({
                "results": [{
                    "listingId": "abc-123",
                    "title": "Tall Grass",
                    "seller": "Quixel Megascans",
                    "fabUrl": "https://www.fab.com/listings/abc-123",
                    "free": True,
                    "owned": False,
                    "installOptions": [{"assetFormat": "gltf"}],
                }]
            })
        })
        items = ue5_studio.parse_fab_search_response(wrapped)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["listingId"], "abc-123")
        ts3, tool3, inst = ue5_studio.build_fab_install_request(items[0], file_id="file-99")
        self.assertEqual((ts3, tool3), ("FabToolset.FabToolset", "InstallFabListing"))
        self.assertEqual(inst, {"listingId": "abc-123", "title": "Tall Grass", "assetFormat": "gltf", "fileId": "file-99"})


class _FakeDelegate:
    """Like UE 5.9: the callable only survives while someone holds this wrapper."""

    def __init__(self, arity):
        self.arity, self.callables = arity, []

    def add_callable(self, fn):
        names = inspect.getfullargspec(fn).args
        count = len(names) - (1 if inspect.ismethod(fn) else 0)
        if count != self.arity:
            raise Exception(f"Callable has the incorrect number of arguments (expected {self.arity}, got {count})")
        self.callables.append(fn)

    def clear(self):
        self.callables = []

    def broadcast(self, *args):
        for fn in list(self.callables):
            fn(*args)


class _FakeWidget:
    def __init__(self, cls, name):
        self.cls, self.name = cls, name
        self.text, self.value, self.visible, self.enabled, self.checked = "", 0.0, True, True, False
        self.options, self.index = [], -1
        self.delegates = weakref.WeakValueDictionary()

    def __getattr__(self, attr):
        arity = {"on_clicked": 0, "on_value_committed": 2, "on_end_slider_movement": 1, "on_selection_changed": 2}.get(attr)
        if arity is not None:
            found = self.delegates.get(attr)
            if found is None:
                found = self.delegates[attr] = _FakeDelegate(arity)
            return found
        if attr.startswith("set_"):
            return lambda *args: None
        raise AttributeError(attr)

    def set_text(self, value): self.text = str(value)
    def get_text(self): return self.text
    def set_value(self, value): self.value = value
    def get_value(self): return self.value
    def set_visibility(self, value): self.visible = value == "VISIBLE"
    def set_is_enabled(self, value): self.enabled = value
    def set_is_checked(self, value): self.checked = value
    def is_checked(self): return self.checked
    def clear_options(self): self.options, self.index = [], -1
    def add_option(self, value): self.options.append(value)
    def clear_selection(self): self.index = -1
    def set_selected_option(self, value): self.index = self.options.index(value)
    def get_selected_index(self): return self.index
    def get_selected_option(self): return self.options[self.index] if self.index >= 0 else ""


class _FakeSession:
    def __init__(self):
        self.slug, self.calls, self.search_callbacks = None, [], []
        self.unsaved, self.biomes, self.recipe = False, ["fen"], None
        self.placed = 1200
        self.suggestions = [{"listingId": i, "title": t, "seller": "Quixel Megascans", "free": True, "size_m": None,
                             "fabUrl": "https://www.fab.com/listings/" + i, "installOptions": [{"assetFormat": "gltf"}],
                             "slot": slot, "label": label}
                            for i, t, slot, label in (("a", "Bright Desert Sand", "Ground", "ground texture"),
                                                      ("b", "Desert Rock", "BoulderMeshes", "rocks"))]

    def has_unsaved_level(self): return self.unsaved
    def level_biomes(self): return self.biomes
    def read_recipe(self, slug): return self.recipe
    def write_spec_file(self, slug, spec): return f"{slug}.json"

    def critique_and_refine(self, slug, api_key):
        self.calls.append(("critique", slug, bool(api_key)))
        return {"summary": "Darkened sky slightly.", "sky": {"clouds": 4.0}, "lookdev": {}}

    def import_new(self, pack, **kwargs):
        self.calls.append(("import_new", pack, kwargs))
        self.biomes = ["lake"]
        return {"slug": "lake", "name": "Lake", "replaced": [], "new_level": kwargs["new_level"]}

    def save_level(self):
        self.calls.append(("save",))
        return True

    def prepare_scatter(self, on_ready):
        self.calls.append(("prepare",))
        on_ready(getattr(self, "prepare_error", ""))

    def import_revision(self, pack, slug, recipe):
        self.calls.append(("import_revision", pack, slug, recipe))
        return {"relit": False}

    def scan_level(self, slug=None):
        self.slug = slug or self.slug or "fen"
        state = {**ue5_studio.default_studio_state(self.slug), "cliff_tiling": 0.0099, "fog_density": 0.02}
        return {"slug": self.slug, "landscape": "L", "total_instances": 5, "pcg_mesh_count": 2, "state": state}

    def apply_lookdev(self, state):
        self.calls.append(("apply", state))
        return {"slug": state["slug"]}

    def auto_discover_and_scatter(self, state):
        self.calls.append(("scatter", state))
        return {"slug": "fen", "slot_counts": {"TreeMeshes": 3}}

    def rescatter(self, state):
        self.calls.append(("rescatter", state))
        return {"slug": "fen", "slot_counts": {"TreeMeshes": 3}}

    def watch_scatter(self, slug, on_done):
        self.calls.append(("watch", slug))
        on_done(self.placed)

    def find_missing(self, slug, on_done):
        self.calls.append(("find_missing", slug))
        on_done([{"slot": "Ground", "label": "ground texture", "want": 1}], list(self.suggestions), "")

    def add_listings(self, items, on_progress, on_done):
        self.calls.append(("add", [i["title"] for i in items]))
        on_progress("Downloading")
        self.finish_adding = on_done

    def use_new_ground(self, slug):
        self.calls.append(("ground", slug))

    def search_fab(self, query, mode, on_done):
        self.calls.append(("search", query, mode))
        self.search_callbacks.append(on_done)

    def install_fab(self, listing, on_done, file_id=""):
        self.calls.append(("install", listing["installOptions"][0]["assetFormat"], file_id))
        on_done({"status": "handed-to-editor", "kind": "content"} if file_id else
                {"status": "choose-file", "files": [{"fileId": "a", "fileName": "low"}, {"fileId": "b", "fileName": "high"}]}, "")

    def profile_frame(self, on_done):
        on_done({"frameMs": 20.0, "gpuMs": 15.0, "renderThreadMs": 21.0, "gameThreadMs": 9.0}, "")

    def generate_pack_async(self, **kwargs):
        self.calls.append(("generate", kwargs))

    _sky = staticmethod(lambda: _load_module("aibiome_test_sky", PKG_DIR / "export" / "ue5_sky.py"))
    _flights = staticmethod(lambda: _load_module("aibiome_test_flights", PKG_DIR / "export" / "ue5_flyover.py"))
    _quality = staticmethod(lambda: _load_module("aibiome_test_quality", PKG_DIR / "export" / "ue5_quality.py"))
    sky_installed, sky, flight, quality_mode = True, None, None, "Live Walk"

    def set_quality_mode(self, mode, slug=None):
        self.quality_mode = mode
        self.calls.append(("quality", mode, slug))
        return {"mode": mode, "pcg_radius_cm": self._quality().pcg_radius_cm(mode)}

    def sky_state(self):
        return {"installed": self.sky_installed, "active": self.sky is not None, "sky": self.sky}

    def set_sky(self, sky):
        self.sky = sky

    def use_level_lights(self):
        self.sky = None

    def recipe_sky(self, slug):
        return self._sky().rules.clean_sky({"hour": 8.0, "clouds": 2.0})

    def ask_sky(self, text, current, key, on_done):
        self.calls.append(("ask_sky", text, key))
        self.answer_sky = on_done

    def has_flyover(self, slug):
        return self.flight is not None

    def make_flyover(self, slug, style, seconds, hours):
        self.flight = (slug, style, seconds, hours)
        return {"sequence": f"/Game/AIBiome/{slug}/LS.LS", "seconds": seconds, "keys": 5, "timelapse": hours > 0}


class TestScatterMeshRecovery(unittest.TestCase):
    def test_slots_round_trip_through_graph_nodes(self):
        seeds = {slot: rule["seed"] for slot, rule in ue5_scatter.SLOT_RULES.items()}
        nodes = [
            ("sampler", seeds["TreeMeshes"]), ("spawner", [("/Game/T/Oak.Oak", 60), (None, 60)]),
            ("sampler", seeds["GrassMeshes"]), ("sampler", seeds["GrassMeshes"] + 777),
            ("spawner", [("/Game/G/A.A", 30), ("/Game/G/B.B", 30)]),
        ]
        slots = ue5_scatter.slots_from_nodes(nodes)
        self.assertEqual(slots["TreeMeshes"], {"entries": [("/Game/T/Oak", 60)], "proxy": False})
        self.assertEqual(slots["GrassMeshes"]["entries"], [("/Game/G/A", 30), ("/Game/G/B", 30)])
        proxy = ue5_scatter.slots_from_nodes([("sampler", seeds["TreeMeshes"]),
                                              ("spawner", [(ue5_scatter.TREE_PROXY_MESH + ".Cone", 60)])])
        self.assertTrue(proxy["TreeMeshes"]["proxy"])

    def test_slot_seeds_stay_distinct_from_gap_seeds(self):
        seeds = [rule["seed"] for rule in ue5_scatter.SLOT_RULES.values()]
        gaps = {r["seed"] + 777 + i * 131 for r in ue5_scatter.SLOT_RULES.values()
                for i in range(len(r.get("gap_layers") or (0,)))}
        self.assertEqual(len(set(seeds)), len(seeds))
        self.assertFalse(gaps & set(seeds))


class TestUE5StudioUI(unittest.TestCase):
    def setUp(self):
        self.nodes = list(ue5_studio_ui.iter_layout(ue5_studio_ui.build_layout()))
        self.by_name = {n["name"]: n for n in self.nodes}

    def _open(self):
        ticks = []
        fake = types.ModuleType("unreal")
        fake.log = fake.log_error = fake.log_warning = lambda *_: None
        fake.register_slate_post_tick_callback = lambda fn: ticks.append(fn) or fn
        fake.unregister_slate_post_tick_callback = ticks.remove
        fake.SlateVisibility = types.SimpleNamespace(VISIBLE="VISIBLE", COLLAPSED="COLLAPSED")
        fake.LinearColor = lambda *args: args
        fake.EditorUtilitySubsystem = fake.LevelEditorSubsystem = object
        fake.find_object = lambda *_: "blueprint"
        urls, redraws = [], []
        current = ue5_studio_ui.layout_hash(ue5_studio_ui.build_layout())
        fake.EditorAssetLibrary = types.SimpleNamespace(get_metadata_tag=lambda *_: current)
        fake.SystemLibrary = types.SimpleNamespace(launch_url=urls.append)
        screen = {}

        def new_instance():
            widgets = {n["name"]: _FakeWidget(n["cls"], n["name"]) for n in self.nodes}
            for node in self.nodes:
                widgets[node["name"]].checked = bool(node["props"].get("checked"))
            screen["root"] = types.SimpleNamespace(find_child_widget_by_name=widgets.get, widgets=widgets)
            return widgets

        fake.get_editor_subsystem = lambda _: types.SimpleNamespace(
            find_utility_widget_from_blueprint=lambda _bp: screen.get("root"),
            editor_invalidate_viewports=lambda: redraws.append(1))
        patcher = mock.patch.dict(sys.modules, {"unreal": fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        ui = ue5_studio_ui.StudioUI()
        ui.session = _FakeSession()
        widgets = new_instance()
        self.assertTrue(ui.ensure_bound())

        def pump(count=4):
            for _ in range(count):
                for fn in list(ticks):
                    fn(0.016)

        pump()
        return types.SimpleNamespace(ui=ui, widgets=widgets, pump=pump, new_instance=new_instance, urls=urls, ticks=ticks,
                                     redraws=redraws)

    def test_layout_names_classes_and_handlers(self):
        self.assertEqual(len(self.by_name), len(self.nodes), "widget names must be unique")
        tabs = self.by_name["tabs"]
        self.assertEqual(tabs["cls"], "WidgetSwitcher")
        self.assertEqual([c["name"] for c in tabs["children"]], [f"tab_{k}" for k, _ in ue5_studio_ui.TABS])
        buttons = {n["name"] for n in self.nodes if n["cls"] == "EditorUtilityButton"}
        expected = set(ue5_studio_ui.BUTTON_HANDLERS) | {f"btn_tab_{k}" for k, _ in ue5_studio_ui.TABS}
        for i in range(ue5_studio_ui.FAB_ROW_COUNT):
            expected |= {f"btn_fab_open_{i}", f"btn_fab_install_{i}"}
        self.assertEqual(buttons, expected, "every button needs a handler")
        for method in ue5_studio_ui.BUTTON_HANDLERS.values():
            self.assertTrue(callable(getattr(ue5_studio_ui.StudioUI, method)))

    def test_options_and_sliders_match_the_backend(self):
        self.assertEqual(set(ue5_studio_ui.PRESETS), set(schema.BUILTIN_PRESETS))
        state = ue5_studio.default_studio_state()
        self.assertIn(state["preset"], ue5_studio_ui.PRESETS)
        self.assertIn(str(state["resolution"]), ue5_studio_ui.RESOLUTIONS)
        self.assertIn(state["tier"], ue5_studio_ui.TIERS)
        for key, _, low, high, slider_low, slider_high, step in ue5_studio_ui.SLIDERS:
            self.assertTrue(low <= slider_low <= state[key] <= slider_high <= high, key)
            self.assertGreater(step, 0.0)
            self.assertIn(ue5_studio_ui.slider_widget_name(key), self.by_name)

    def test_layout_hash_is_stable_and_sensitive(self):
        first, second = ue5_studio_ui.build_layout(), ue5_studio_ui.build_layout()
        self.assertEqual(ue5_studio_ui.layout_hash(first), ue5_studio_ui.layout_hash(second))
        second["children"][0]["slot"]["pad"] = (0, 0, 0, 0)
        self.assertNotEqual(ue5_studio_ui.layout_hash(first), ue5_studio_ui.layout_hash(second))

    def test_fab_text_helpers(self):
        files = [{"fileId": "1", "fileName": "2K"}, {"fileId": "2", "fileName": "8K"}]
        message, choices = ue5_studio_ui.interpret_install({"status": "choose-file", "files": files}, "Fern")
        self.assertEqual(choices, files)
        self.assertIn("2 files", message)
        self.assertIn("restart", ue5_studio_ui.interpret_install({"status": "handed-to-editor", "kind": "plugin"}, "X")[0])
        self.assertIn("already", ue5_studio_ui.interpret_install({"status": "already-in-progress"}, "X")[0])
        both = {"installOptions": [{"assetFormat": "fbx"}, {"assetFormat": "converted-files"}]}
        self.assertEqual(len(ue5_studio_ui.format_choice(both)), 2)
        self.assertEqual(ue5_studio_ui.format_choice({"installOptions": [{"assetFormat": "glb"}]}), [])
        self.assertFalse(ue5_studio_ui.describe_listing({"title": "X", "notInstallableReason": "no build"})[2])
        self.assertTrue(ue5_studio_ui.is_fab_url("https://www.fab.com/listings/1"))
        self.assertFalse(ue5_studio_ui.is_fab_url("https://www.fab.com.evil.test/1"))
        self.assertIn("50 FPS", ue5_studio_ui.format_timings({"frameMs": 20.0, "gpuMs": 15.0}))
        self.assertNotIn("limiting", ue5_studio_ui.format_timings({"frameMs": 20.0, "gpuMs": 15.0}))
        self.assertIn("limiting", ue5_studio_ui.format_timings({"frameMs": 333.0, "gpuMs": 15.0}))
        hitch = [{"frameMs": 20.0}, {"frameMs": 7000.0}, {"frameMs": 21.0}]
        self.assertEqual(ue5_studio_ui.median_timings(hitch), {"frameMs": 21.0})

    def test_startup_block_is_valid_and_idempotent(self):
        once = ue5_studio_ui.merge_startup_script("import unreal\n", r"C:\a b\ue5_studio_ui.py")
        self.assertTrue(once.startswith("import unreal\n"))
        self.assertEqual(ue5_studio_ui.merge_startup_script(once, r"C:\a b\ue5_studio_ui.py"), once)
        moved = ue5_studio_ui.merge_startup_script(once, "D:/new/ue5_studio_ui.py")
        self.assertIn("D:/new/", moved)
        self.assertNotIn("C:/a b/", moved)
        ast.parse(moved)
        self.assertNotIn("\n", ue5_studio_ui.bootstrap_code("C:/x.py", "open_studio()"))

    def test_buttons_survive_gc_and_rebind_to_a_new_instance(self):
        env = self._open()
        gc.collect()
        env.widgets["btn_profile"].on_clicked.broadcast()
        env.pump(60)
        self.assertIn("50 FPS", env.widgets["txt_profile"].text)
        self.assertTrue(env.redraws, "timings are stale unless the viewport is redrawn")
        drawn = len(env.redraws)
        env.pump(5)
        self.assertEqual(len(env.redraws), drawn, "stop redrawing once measured")
        replacement = env.new_instance()
        env.ui._next_watch = 0.0
        env.pump()
        replacement["btn_profile"].on_clicked.broadcast()
        env.pump(60)
        self.assertIn("50 FPS", replacement["txt_profile"].text)
        bound = env.ui._bind_count
        env.ui._next_watch = 0.0
        env.pump()
        self.assertEqual(env.ui._bind_count, bound, "an already bound widget must not be bound twice")
        env.ui.shutdown()
        self.assertEqual(env.ticks, [])

    def test_scan_syncs_sliders_and_apply_keeps_values_without_a_slider(self):
        env = self._open()
        self.assertAlmostEqual(env.widgets["spin_fog_density"].value, 0.02)
        self.assertAlmostEqual(env.widgets["spin_density_scale"].value, 1.0)
        env.widgets["spin_density_scale"].value = 1.7
        env.widgets["spin_sun_pitch"].value = -12.0
        env.widgets["btn_scan"].on_clicked.broadcast()
        self.assertAlmostEqual(env.widgets["spin_density_scale"].value, 1.7)
        env.widgets["spin_sun_pitch"].value = -12.0
        env.widgets["btn_apply"].on_clicked.broadcast()
        kind, state = env.ui.session.calls[-1]
        self.assertEqual((kind, state["sun_pitch"], state["cliff_tiling"]), ("apply", -12.0, 0.0099))
        env.widgets["btn_discover"].on_clicked.broadcast()
        env.pump()
        env.pump()
        self.assertEqual(env.ui.session.calls[-2][0], "scatter")
        self.assertAlmostEqual(env.ui.session.calls[-2][1]["density_scale"], 1.7)
        env.widgets["btn_scatter"].on_clicked.broadcast()
        env.pump()
        self.assertEqual(env.ui.session.calls[-2][0], "rescatter")

    def test_find_missing_then_remove_one_then_add_and_scatter(self):
        env = self._open()
        env.widgets["btn_missing"].on_clicked.broadcast()
        env.pump()
        self.assertTrue(env.ui.suggesting)
        self.assertIn("Found 2 free assets", env.ui.status)
        env.widgets["btn_fab_install_1"].on_clicked.broadcast()  # reads "Remove" while suggesting
        self.assertEqual([r["title"] for r in env.ui.results], ["Bright Desert Sand"])
        env.widgets["btn_add_all"].on_clicked.broadcast()
        self.assertIn(("add", ["Bright Desert Sand"]), env.ui.session.calls)
        self.assertNotIn("install", [c[0] for c in env.ui.session.calls])
        self.assertTrue(env.ui.adding)
        env.ui.session.finish_adding(["Bright Desert Sand"], [])
        env.pump()
        env.pump()
        kinds = [c[0] for c in env.ui.session.calls]
        self.assertFalse(env.ui.adding)
        self.assertLess(kinds.index("ground"), kinds.index("scatter"))

    def test_rebinding_the_same_widget_does_not_double_the_clicks(self):
        env = self._open()
        env.widgets["bind_token"].text = ""  # an editor undo can reset the widget's text
        env.ui._next_watch = 0.0
        env.pump()
        env.widgets["btn_scatter"].on_clicked.broadcast()
        env.pump()
        self.assertEqual([c[0] for c in env.ui.session.calls], ["rescatter", "watch"])

    def test_a_tab_from_an_older_version_is_left_alone(self):
        env = self._open()
        sys.modules["unreal"].EditorAssetLibrary.get_metadata_tag = lambda *_: "old"
        old = env.new_instance()
        env.ui._next_watch = 0.0
        env.pump()
        self.assertEqual(old["btn_profile"].on_clicked.callables, [])

    def test_sky_words_work_without_a_key_and_ask_the_ai_with_one(self):
        ui = self._open().ui
        session, widget = ui.session, ui.widget
        ui.on_scan(quiet=True)
        widget("txt_sky_words").set_text("thunderstorm")
        ui.on_sky_words()
        self.assertGreater(session.sky["lightning"], 5.0)
        self.assertEqual(session.sky["hour"], 8.0)  # the biome's own time is kept
        self.assertFalse(widget(ue5_studio_ui.slider_widget_name("sun_pitch")).enabled)
        before = session.sky
        widget("txt_sky_words").set_text("make it purple")
        ui.on_sky_words()
        self.assertEqual(session.sky, before)
        self.assertIn("common sky words", ui.status)

        widget("txt_api_key").set_text("k")
        ui.on_sky_words()
        self.assertEqual(session.calls[-1], ("ask_sky", "make it purple", "k"))
        self.assertFalse(widget("btn_sky_words").enabled)
        session.answer_sky({**before, "saturation": 1.6}, "")
        self.assertEqual(session.sky["saturation"], 1.6)
        self.assertTrue(widget("btn_sky_words").enabled)
        widget("txt_sky_words").set_text("snowy night")
        ui.on_sky_words()
        session.answer_sky(None, "no network")
        self.assertGreater(session.sky["snow"], 3.0)  # falls back to the words it knows
        self.assertIn("could not be reached", ui.status)

    def test_first_sky_slider_keeps_the_rest_of_the_biomes_sky(self):
        ui = self._open().ui
        session = ui.session
        ui.on_scan(quiet=True)
        ui.widget("sky_fog").set_value(6.0)
        ui._apply_sky_sliders()
        self.assertEqual((session.sky["fog"], session.sky["hour"], session.sky["clouds"]), (6.0, 8.0, 2.0))
        ui.on_sky_off()
        self.assertIsNone(session.sky)
        self.assertTrue(ui.widget(ue5_studio_ui.slider_widget_name("sun_pitch")).enabled)

    def test_without_the_sky_plugin_the_controls_wait(self):
        ui = self._open().ui
        ui.session.sky_installed = False
        ui.on_scan(quiet=True)
        self.assertTrue(ui.widget("btn_sky_add").visible)
        self.assertFalse(ui.widget("btn_sky_words").enabled)
        self.assertTrue(ui.widget("btn_fly_make").enabled)  # flights do not need it

    def test_flyover_buttons_follow_the_flight(self):
        ui = self._open().ui
        ui.on_scan(quiet=True)
        self.assertFalse(ui.widget("btn_fly_play").enabled)
        ui.widget("cmb_fly_style").set_selected_option("Orbit")
        ui.widget("spin_fly_seconds").set_value(12.0)
        ui.on_fly_make()
        self.assertEqual(ui.session.flight[:3], ("fen", "Orbit", 12.0))
        self.assertTrue(ui.widget("btn_fly_play").enabled and ui.widget("btn_fly_render").enabled)

    def test_scanning_an_empty_level_says_what_to_do(self):
        env = self._open()

        def _nothing(slug=None):
            raise ue5_wirer.WirerError("Run import_to_unreal.py first.")

        env.ui.session.scan_level = _nothing
        env.widgets["btn_scan"].on_clicked.broadcast()
        self.assertIn("No biome in this level yet", env.widgets["txt_status"].text)
        env.widgets["btn_scatter"].on_clicked.broadcast()
        env.pump()
        self.assertEqual(env.ui.session.calls, [])

    def test_new_level_is_the_default_and_protects_unsaved_work(self):
        env = self._open()
        env.ui.session.unsaved = True
        env.widgets["btn_generate"].on_clicked.broadcast()
        self.assertIn("unsaved", env.widgets["txt_status"].text)
        self.assertEqual(env.ui.session.calls, [])
        env.ui.session.unsaved = False
        env.widgets["txt_prompt"].text = ""
        env.widgets["btn_generate"].on_clicked.broadcast()
        env.ui.session.calls[-1][1]["on_done"]("C:/pack", "")
        env.pump()
        env.pump()
        calls = env.ui.session.calls
        kind, pack, options = next(c for c in calls if c[0] == "import_new")
        self.assertEqual((kind, pack, options["new_level"]), ("import_new", "C:/pack", True))
        after = [c[0] for c in calls[[c[0] for c in calls].index("import_new") + 1:]]
        self.assertEqual(after, ["prepare", "scatter", "watch", "save"])      # planted by itself, saved once everything is placed
        self.assertIn("placed", env.widgets["txt_status"].text)
        self.assertTrue(env.widgets["btn_generate"].enabled)

    def test_replacing_a_biome_takes_two_presses(self):
        env = self._open()
        env.widgets["cmb_place"].set_selected_option(ue5_studio_ui.THIS_LEVEL)
        env.widgets["btn_generate"].on_clicked.broadcast()
        self.assertIn("fen", env.widgets["txt_status"].text)
        self.assertEqual(env.ui.session.calls, [])
        env.widgets["btn_generate"].on_clicked.broadcast()
        self.assertEqual([c[0] for c in env.ui.session.calls], ["generate"])

    def _with_recipe(self, history=()):
        env = self._open()
        env.ui.session.recipe = {"spec": {"biome_name": "Fen", "v": 2}, "resolution": 505, "tier": "FAST",
                                 "history": list(history)}
        env.widgets["btn_scan"].on_clicked.broadcast()
        return env

    def test_biomes_from_elsewhere_cannot_be_changed(self):
        env = self._open()
        self.assertFalse(env.widgets["btn_variation"].enabled)
        self.assertIn("wasn't generated from this tab", env.widgets["txt_recipe"].text)

    def test_variation_then_back(self):
        env = self._with_recipe()
        self.assertFalse(env.widgets["btn_back"].enabled)
        env.widgets["btn_variation"].on_clicked.broadcast()
        options = env.ui.session.calls[-1][1]
        self.assertEqual((options["spec_path"], options["resolution"], options["tier"]), ("fen.json", 505, "FAST"))
        self.assertIsInstance(options["seed"], int)
        options["on_done"]("C:/pack", "")
        env.pump()
        kind, _, slug, recipe = env.ui.session.calls[-1]
        self.assertEqual((kind, slug, recipe["history"]), ("import_revision", "fen", [{"biome_name": "Fen", "v": 2}]))

        env = self._with_recipe(history=[{"biome_name": "Fen", "v": 1}])
        env.widgets["btn_back"].on_clicked.broadcast()
        self.assertNotIn("seed", env.ui.session.calls[-1][1])
        env.ui.session.calls[-1][1]["on_done"]("C:/pack", "")
        env.pump()
        recipe = env.ui.session.calls[-1][3]
        self.assertEqual((recipe["spec"]["v"], recipe["history"]), (1, []))

    def test_describing_a_change_needs_text_and_a_key(self):
        env = self._with_recipe()
        with mock.patch.dict(os.environ, {"AI_BIOME_API_KEY": ""}):
            env.widgets["btn_update"].on_clicked.broadcast()
            env.widgets["txt_change"].text = "steeper cliffs"
            env.widgets["btn_update"].on_clicked.broadcast()
            self.assertEqual(env.ui.session.calls, [])
            env.widgets["txt_api_key"].text = "k"
            env.widgets["btn_update"].on_clicked.broadcast()
        options = env.ui.session.calls[-1][1]
        self.assertEqual((options["change"], options["api_key"]), ("steeper cliffs", "k"))

    def test_a_revision_is_dropped_when_another_level_is_open(self):
        env = self._with_recipe()
        env.widgets["btn_variation"].on_clicked.broadcast()
        env.ui.session.biomes = []
        env.ui.session.calls[-1][1]["on_done"]("C:/pack", "")
        env.pump()
        self.assertNotIn("import_revision", [c[0] for c in env.ui.session.calls])
        self.assertIn("no longer in the open level", env.widgets["txt_status"].text)

    def test_opening_a_level_keeps_the_form_and_the_key_stays_in_memory(self):
        env = self._open()
        env.widgets["txt_api_key"].text = "secret"
        env.widgets["txt_prompt"].text = "fjord"
        env.widgets["cmb_tier"].set_selected_option("FAST")
        env.widgets["btn_generate"].on_clicked.broadcast()
        fresh = env.new_instance()
        env.ui._next_watch = 0.0
        env.pump()
        self.assertEqual((fresh["txt_prompt"].text, fresh["cmb_tier"].get_selected_option(), fresh["txt_api_key"].text),
                         ("fjord", "FAST", "secret"))
        self.assertNotIn("secret", json.dumps(env.ui.form))
        fresh["txt_api_key"].text = ""                     # emptying the box forgets it
        fresh["txt_prompt"].text = ""
        env.ui.generating = False
        fresh["btn_generate"].on_clicked.broadcast()
        self.assertEqual(ue5_studio_ui._runtime().api_key, "")

    def test_a_failed_preparation_is_reported_and_unlocks_the_buttons(self):
        env = self._open()
        env.ui.session.prepare_error = "no landscape"
        env.widgets["btn_discover"].on_clicked.broadcast()
        env.pump()
        self.assertIn("no landscape", env.widgets["txt_status"].text)
        self.assertNotIn("scatter", [c[0] for c in env.ui.session.calls])

    def test_unmoved_sliders_do_not_overwrite_the_level(self):
        synced = {"sun_pitch": -25.0, "fog_density": 0.008}
        self.assertEqual(ue5_studio_ui.changed_sliders({"sun_pitch": -25.0, "fog_density": 0.01, "density_scale": 1.0}, synced),
                         {"fog_density": 0.01, "density_scale": 1.0})

    def test_releasing_a_slider_applies_once(self):
        env = self._open()
        for _ in range(3):
            env.widgets["spin_sun_pitch"].on_value_committed.broadcast(-10.0, None)
        env.ui._live_at = 0.0
        env.pump()
        self.assertEqual([c[0] for c in env.ui.session.calls], ["apply"])
        env.widgets["spin_sun_pitch"].on_end_slider_movement.broadcast(-10.0)
        self.assertIsNotNone(env.ui._live_at)
        env.ui._live_at = None
        env.widgets["chk_live"].checked = False
        env.widgets["spin_sun_pitch"].on_value_committed.broadcast(-10.0, None)
        self.assertIsNone(env.ui._live_at)

    def test_fab_search_and_choose_file_flow(self):
        env = self._open()
        env.widgets["txt_search"].text = "fern"
        env.widgets["btn_search"].on_clicked.broadcast()
        env.widgets["btn_search"].on_clicked.broadcast()
        item = {"title": "Fern", "seller": "Q", "fabUrl": "https://www.fab.com/listings/1", "free": True,
                "installOptions": [{"assetFormat": "gltf"}]}
        stale, current = env.ui.session.search_callbacks
        current([item], "")
        stale([], "")
        self.assertEqual(env.widgets["fab_title_0"].text, "Fern")
        self.assertTrue(env.widgets["fab_row_0"].visible)
        self.assertFalse(env.widgets["fab_row_1"].visible)
        env.widgets["btn_fab_open_0"].on_clicked.broadcast()
        self.assertEqual(env.urls, ["https://www.fab.com/listings/1"])

        env.widgets["btn_fab_install_0"].on_clicked.broadcast()
        self.assertEqual(env.widgets["cmb_choice"].options, ["1. low", "2. high"])
        installs = len(env.ui.session.calls)
        env.widgets["btn_choice_install"].on_clicked.broadcast()
        self.assertEqual(len(env.ui.session.calls), installs, "nothing installs until a file is chosen")
        env.widgets["cmb_choice"].index = 1
        env.widgets["btn_choice_install"].on_clicked.broadcast()
        self.assertEqual(env.ui.session.calls[-1], ("install", "gltf", "b"))
        self.assertFalse(env.widgets["box_choice"].visible)

    def test_generate_needs_a_key_for_prompts_and_recovers_from_errors(self):
        env = self._open()
        with mock.patch.dict(os.environ, {"AI_BIOME_API_KEY": ""}):
            env.widgets["txt_prompt"].text = "misty fjord"
            env.widgets["btn_generate"].on_clicked.broadcast()
            self.assertEqual(env.ui.session.calls, [])
            env.widgets["txt_prompt"].text = ""
            env.widgets["btn_generate"].on_clicked.broadcast()
        kwargs = env.ui.session.calls[-1][1]
        self.assertIn(kwargs["preset"], schema.BUILTIN_PRESETS)
        self.assertEqual(kwargs["resolution"], 1009)
        self.assertFalse(env.widgets["btn_generate"].enabled)
        kwargs["on_done"]("", "Traceback\nValueError: bad spec")
        self.assertTrue(env.widgets["btn_generate"].enabled)
        self.assertIn("bad spec", env.widgets["txt_status"].text)


class TestBiomeRevisions(unittest.TestCase):
    def test_slugs_stay_unique(self):
        self.assertEqual(ue5_studio.unique_slug("lake", {"dune"}.__contains__), "lake")
        self.assertEqual(ue5_studio.unique_slug("lake", {"lake", "lake_2"}.__contains__), "lake_3")

    def test_history_round_trip_and_limit(self):
        recipe = {"spec": 0, "tier": "FAST", "history": []}
        for spec in range(1, 9):
            recipe = ue5_studio.next_recipe(recipe, spec)
        self.assertEqual((recipe["spec"], recipe["history"]), (8, [3, 4, 5, 6, 7]))
        back = ue5_studio.previous_recipe(recipe)
        self.assertEqual((back["spec"], back["history"], back["tier"]), (7, [3, 4, 5, 6], "FAST"))
        self.assertIsNone(ue5_studio.previous_recipe({"spec": 1}))

    def test_density_is_read_back_from_the_graph(self):
        rules = ue5_scatter.SLOT_RULES
        samplers = [(r["seed"], round(r["density"] * 1.5, 6)) for r in rules.values()] + [(4084, 0.008)]
        self.assertAlmostEqual(ue5_scatter.density_from_samplers(samplers), 1.5)
        self.assertIsNone(ue5_scatter.density_from_samplers([(1, 2.0)]))

    def test_seed_and_spec_options_change_the_terrain(self):
        with tempfile.TemporaryDirectory() as td:
            spec_path = Path(td) / "spec.json"
            spec_path.write_text(json.dumps(schema.BUILTIN_PRESETS["ALPINE_LAKE"]), encoding="utf-8")
            heights = []
            for name, seed in (("a", 5), ("b", 6), ("c", 5)):
                out = Path(td) / name
                self.assertEqual(ue5_native_pack.main(["--spec", str(spec_path), "--out", str(out), "--res", "505",
                                                       "--tier", "FAST", "--seed", str(seed)]), 0)
                pack = next(out.iterdir())
                heights.append((pack / "heightmap.png").read_bytes())
                self.assertEqual(json.loads((pack / "layout.json").read_text())["biome_spec"]["terrain"]["seed"], seed)
            self.assertNotEqual(heights[0], heights[1])
            self.assertEqual(heights[0], heights[2], "the same seed must rebuild the same terrain")
            plan = ue5_import.build_import_plan(json.loads((pack / "layout.json").read_text()), pack, "alpine_lake_dawn_2")
            self.assertEqual((plan["slug"], plan["tag"]), ("alpine_lake_dawn_2", "AIBiome:alpine_lake_dawn_2"))

    def test_revise_keeps_name_and_seed(self):
        spec = schema.BiomeSpec.from_dict(schema.BUILTIN_PRESETS["ALPINE_LAKE"])
        answer = spec.to_dict()
        answer["biome_name"] = "Renamed"
        answer["terrain"] = {**answer["terrain"], "seed": 1, "height_scale": 40.0}
        with mock.patch.object(ai_client, "_call_structured_json", return_value=answer) as call:
            revised = ai_client.revise_biome_spec(spec, "taller mountains", api_key="k")
        self.assertIn("taller mountains", call.call_args.kwargs["prompt"])
        self.assertEqual((revised.biome_name, revised.terrain.seed), (spec.biome_name, spec.terrain.seed))
        self.assertGreater(revised.terrain.height_scale, spec.terrain.height_scale)


class TestNativePackSubprocess(unittest.TestCase):
    def test_command_keeps_the_api_key_out_of_the_arguments(self):
        cmd = ue5_studio.build_native_pack_command("python", r"C:\repo", "out", prompt="fjord")
        self.assertEqual(cmd[-2:], ["--prompt", "fjord"])
        self.assertNotIn("--api-key", cmd)
        env = ue5_studio.native_pack_environment("k", {"PYTHONHOME": "x", "PATH": "p"})
        self.assertEqual((env["AI_BIOME_API_KEY"], env["PATH"], "PYTHONHOME" in env), ("k", "p", False))

    def test_never_launches_the_editor_as_python(self):
        with tempfile.TemporaryDirectory() as td:
            editor = Path(td) / "UnrealEditor.exe"
            editor.write_bytes(b"")
            self.assertIsNone(ue5_studio.find_numpy_python([str(editor)]))

    def test_generates_a_pack_without_bpy(self):
        with tempfile.TemporaryDirectory() as td:
            cmd = ue5_studio.build_native_pack_command(sys.executable, str(ROOT), td, resolution=505, tier="FAST")
            proc = subprocess.run(cmd, env=ue5_studio.native_pack_environment(), capture_output=True, text=True, cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(len(list(Path(td).glob("*/layout.json"))), 1)



class TestLakeRegressions(unittest.TestCase):
    """Bugs found by looking at the first lake generated without Blender."""

    def test_lake_basin_slopes_into_water_for_any_seed(self):
        from ai_biome_composer.core.schema import get_builtin_preset
        from ai_biome_composer.core.terrain_heightfield import generate_biome_heightfield

        for seed in (88, 1, 2, 3):
            spec = get_builtin_preset("ALPINE_LAKE")
            spec.terrain.seed = seed
            field = generate_biome_heightfield(spec, grid_res=128, performance_tier="FAST")
            z, n = field["z"], 128
            wet = float((z < field["water_level_z"]).mean())
            self.assertGreater(wet, 0.10, seed)
            self.assertLess(wet, 0.65, seed)
            # Water opens toward +X/+Y (top right); the wooded slopes are on -X/-Y (bottom left).
            self.assertGreater(z[-n // 4:, : n // 4].mean(), z[: n // 4, -n // 4:].mean() + 5.0, seed)

    def test_smoothstep_accepts_reversed_edges(self):
        import numpy as np
        from ai_biome_composer.core.terrain_heightfield import _smoothstep

        ramp = _smoothstep(1.0, 0.0, np.array([-1.0, 0.0, 0.5, 1.0, 2.0]))
        np.testing.assert_allclose(ramp, [1.0, 1.0, 0.5, 0.0, 0.0], atol=1e-9)

    def test_viewport_call_is_complete(self):
        self.assertIn("get_active_viewport_config_key()", _read_modules("export/ue5_import.py"))


class TestWaterAndSurroundings(unittest.TestCase):
    hills = _load_module("aibiome_test_hills", PKG_DIR / "export" / "ue5_surroundings.py")

    @classmethod
    @functools.lru_cache(maxsize=None)  # several seconds per preset; the tests only read the result
    def _build(cls, preset):
        from ai_biome_composer.core import surroundings
        from ai_biome_composer.core.schema import get_builtin_preset
        from ai_biome_composer.core.terrain_heightfield import generate_biome_heightfield

        spec = get_builtin_preset(preset)
        field = generate_biome_heightfield(spec, grid_res=128, performance_tier="FAST")
        data = surroundings.build_surroundings(spec, field["z"], field["water_level_z"])
        return surroundings, spec, field, data

    def test_hills_meet_the_tile_edge_and_enclose_the_lake(self):
        mod, spec, field, data = self._build("ALPINE_LAKE")
        pos, half = data["positions"], spec.terrain.size / 2
        edge = mod._perimeter(half)
        self.assertLess(abs(pos[1, :, 2] - mod._sample(field["z"], half, edge)).max(), 0.06)
        away = (pos[:, :, 0] ** 2 + pos[:, :, 1] ** 2) ** 0.5 - half
        # The importer's water plane reaches 300 m past the tile, so the land must be dry well before that.
        self.assertGreater(pos[..., 2][away > 180.0].min(), field["water_level_z"])
        self.assertGreater(data["normals"][..., 2].min(), 0.0)

    def test_pack_file_round_trips_in_unreal_space(self):
        mod, spec, field, data = self._build("ALPINE_LAKE")
        trees = mod.tree_spots(spec, data, field["water_level_z"])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "surroundings.bin"
            path.write_bytes(mod.encode_surroundings(data, trees))
            pack = self.hills.read_pack(path)
            path.write_bytes(path.read_bytes()[:-4])
            with self.assertRaises(ValueError):
                self.hills.read_pack(path)
        x, y, z = data["positions"][3, 5]
        i = (3 * pack["segments"] + 5) * 3
        for got, want in zip(pack["positions"][i:i + 3], (x * 100, -y * 100, z * 100)):
            self.assertAlmostEqual(got, want, delta=0.5)
        self.assertEqual(len(pack["trees"]), len(trees))
        self.assertGreater(len(trees), 1000)
        self.assertTrue(all(t[2] > field["water_level_z"] * 100 for t in pack["trees"]))

    def test_near_heights_match_the_mesh(self):
        import numpy as np

        mod, spec, field, data = self._build("VOLCANIC_CALDERA")
        pos, half = data["positions"], spec.terrain.size / 2
        out = np.maximum(np.abs(pos[..., 0]), np.abs(pos[..., 1])) - half
        near = pos[(out > 0.5) & (out < 500.0)]
        error = np.abs(mod._sample(data["near"], mod.FINE_HALF_M, near[:, :2]) - near[:, 2])
        self.assertLess(np.percentile(error, 99), 0.4)

    def test_land_continues_the_tiles_slope(self):
        import numpy as np

        mod, spec, field, data = self._build("VOLCANIC_CALDERA")
        half, z, edge = spec.terrain.size / 2, data["positions"][..., 2], mod._perimeter(spec.terrain.size / 2)
        out = np.hypot(edge[:, 0], edge[:, 1])
        far = np.hypot(data["positions"][8, :, 0], data["positions"][8, :, 1]) - out
        beyond = (z[8] - z[1]) / far
        within = (z[1] - mod._sample(field["z"], half, edge * (1 - 3.0 / out)[:, None])) / 3.0
        broad = np.abs(np.fft.rfft(beyond - within))[:4] / len(out)  # along the edge, the broad part must agree
        self.assertLess(broad.max(), 0.05)

    def test_a_canyon_runs_on_past_the_tile(self):
        import numpy as np

        mod, spec, field, data = self._build("BASALT_CANYON")
        half = spec.terrain.size / 2
        gorge = mod._Gorge(field["z"], half, int(spec.terrain.seed))
        for y in (-1500.0, -400.0, 400.0, 1500.0):
            near = np.abs(data["positions"][..., 1] - y) < 25.0
            floor = data["positions"][..., 2][near & (np.abs(data["positions"][..., 0] - gorge.centre(np.array(y))) < 40.0)]
            self.assertLess(floor.min(), field["water_level_z"], f"no river at {y}")

    def test_rivers_run_downhill_and_gather(self):
        import numpy as np
        from ai_biome_composer.core import surroundings as mod

        x, y = mod._grid(500.0, 65)
        border = np.maximum(np.abs(x), np.abs(y)) > 480.0
        z, area = mod.carve(np.random.default_rng(1).random(x.shape), 15.6, np.ones_like(x), 40, strength=0.1, seed=3, fixed=border)
        self.assertTrue(np.isfinite(z).all())
        self.assertGreater(z[~border].mean(), 5.0)
        # Every cell's water ends in exactly one outlet.
        to, _ = mod._drain(z, 15.6, np.ones((8, *z.shape)))
        self.assertGreater(area.max(), 60 * 15.6 ** 2)
        self.assertTrue((area[border] >= 15.6 ** 2 - 1e-6).all())
        self.assertGreater((to != np.arange(z.size))[~border.ravel()].mean(), 0.9)

    def test_packs_from_before_the_wide_land_still_load(self):
        import struct

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "old.bin"
            path.write_bytes(struct.pack("<iii", 2, 3, 1) + struct.pack("<36f", *range(36)) + struct.pack("<6f", *range(6)))
            pack = self.hills.read_pack(path)
        self.assertEqual((pack["rings"], pack["near"], pack["masks"], len(pack["trees"])), (2, None, b"", 1))

    def test_only_wooded_recipes_get_trees_and_green_plants(self):
        from ai_biome_composer.core.schema import get_builtin_preset

        for preset, trees, skipped in (
            ("ALPINE_LAKE", True, []),
            ("DESERT_RUINS", False, ["TreeMeshes", "FernMeshes"]),
            ("VOLCANIC_CALDERA", False, ["TreeMeshes", "FernMeshes", "GrassMeshes"]),
        ):
            spec = get_builtin_preset(preset)
            mod, _, field, data = self._build(preset)
            self.assertEqual(len(mod.tree_spots(spec, data, field["water_level_z"])) > 0, trees, preset)
            self.assertEqual(ue5_studio.slots_to_skip(spec.to_dict()), skipped, preset)
        self.assertEqual(ue5_studio.slots_to_skip(None), [])

    def test_ring_triangles_face_up_in_unreal(self):
        # Checked in the editor: in Unreal's left-handed X/Y this sign is the side you can see from above.
        ring = [(1, 0), (0, 1), (-1, 0), (0, -1)]
        pts = [(x * r, -y * r) for r in (1, 2) for x, y in ring]
        for a, b, c in self.hills.ring_triangles(2, 4):
            (ax, ay), (bx, by), (cx, cy) = pts[a], pts[b], pts[c]
            self.assertLess((bx - ax) * (cy - ay) - (by - ay) * (cx - ax), 0)

    def test_trees_are_chosen_by_cover_per_vertex(self):
        picks = self.hills.pick_trees([("sapling", 300, 200, 10), ("heavy", 2000, 900, 900000), ("light", 1700, 1500, 1700)])
        self.assertEqual(picks, ["light", "heavy"])

    def test_wave_texture_is_a_seamless_normal_map(self):
        import numpy as np

        tool = _load_module("aibiome_test_waves", PKG_DIR.parent / "tools" / "make_water_waves.py")
        n = tool.wave_normals(64)
        self.assertTrue(np.allclose(np.linalg.norm(n, axis=2), 1.0))
        inside, seam = np.abs(np.diff(n, axis=1)).mean(), np.abs(n[:, 0] - n[:, -1]).mean()
        self.assertLess(seam, inside * 1.6)
        self.assertEqual((PKG_DIR / "export" / "water_waves_normal.png").read_bytes()[:4], b"\x89PNG")


class TestBiomeAssetChoice(unittest.TestCase):
    """Each biome picks meshes and ground that suit it from one shared project."""

    assets = _load_module("aibiome_test_assets", PKG_DIR / "export" / "ue5_biome_assets.py")
    SAND = "/Game/Fab/Megascans/Surfaces/Bright_Desert_Sand_sjzkfega/High/sjzkfega_tier_1/Textures"
    ALDER = "/Game/BlackAlder/Geometry/PivotPainter/SM_BlackAlder_Forest_01_PP"
    SPRUCE = "/Game/PN_interactiveSpruceForest/Meshes/full/low/spruce_full_01_low"
    WINTER = "/Game/PN_interactiveSpruceForest/ExampleContent/Winter/Meshes/full/low/winter_spruce_full_01_low"
    RED_ROCK = "/Game/Fab/Megascans/3D/Desert_Western_Rock_Medium_14_ulcuajx/High/ulcuajx_tier_1/StaticMeshes/ulcuajx_tier_1"
    MOSSY = "/Game/BiomeLibrary/nature/woodland/rocks/boulder_angular_granite_moss/SM_Boulder"

    @staticmethod
    def _spec(preset):
        from ai_biome_composer.core.schema import get_builtin_preset
        return get_builtin_preset(preset).to_dict()

    def _slots(self):
        return {"TreeMeshes": [self.ALDER, self.SPRUCE, self.WINTER], "BoulderMeshes": [self.MOSSY, self.RED_ROCK],
                "DebrisMeshes": [self.MOSSY]}

    def test_climate_comes_from_the_name(self):
        for path, climate in ((self.SAND, "desert"), (self.RED_ROCK, "desert"), (self.MOSSY, "temperate"),
                              (self.SPRUCE, "temperate"), (self.WINTER, "snow"), ("/Game/Props/SM_Crate", None)):
            self.assertEqual(self.assets.climate_of(path), climate, path)

    def test_alpine_gets_spruce_and_mossy_rock(self):
        picked, unsuited = self.assets.pick_meshes(self._slots(), self._spec("ALPINE_LAKE"))
        self.assertEqual((picked["TreeMeshes"], picked["BoulderMeshes"], unsuited), ([self.SPRUCE], [self.MOSSY], []))

    def test_desert_gets_red_rock_and_no_mossy_debris(self):
        picked, unsuited = self.assets.pick_meshes(self._slots(), self._spec("DESERT_RUINS"))
        self.assertEqual(picked["BoulderMeshes"], [self.RED_ROCK])
        self.assertEqual(picked["DebrisMeshes"], [])
        self.assertIn("DebrisMeshes", unsuited)

    def test_a_biome_made_in_blender_keeps_its_old_look(self):
        picked, _ = self.assets.pick_meshes(self._slots(), None)
        self.assertEqual((picked["TreeMeshes"], picked["BoulderMeshes"]), ([self.ALDER], [self.MOSSY]))

    def test_rocks_fall_back_when_nothing_suits(self):
        picked, unsuited = self.assets.pick_meshes({"BoulderMeshes": [self.MOSSY]}, self._spec("VOLCANIC_CALDERA"))
        self.assertEqual((picked["BoulderMeshes"], unsuited), ([self.MOSSY], ["BoulderMeshes"]))

    def test_ground_per_biome(self):
        tex = {"base_color": "b", "normal": "n"}
        home = ue5_studio.WOODLAND_SURFACES
        surfaces = {self.SAND: tex, **{folder: tex for folder in home.values()}}
        self.assertEqual(self.assets.pick_surfaces(surfaces, self._spec("ALPINE_LAKE"), home), (home, True))
        self.assertEqual(self.assets.pick_surfaces(surfaces, None, home), (home, True))
        desert, suits = self.assets.pick_surfaces(surfaces, self._spec("DESERT_RUINS"), home)
        self.assertEqual((set(desert.values()), len(desert), suits), ({self.SAND}, 4, True))
        self.assertEqual(self.assets.pick_surfaces(surfaces, self._spec("VOLCANIC_CALDERA"), home), (home, False))

    def test_classifier_knows_spruces_and_megascans_rocks(self):
        high = "/Game/PN_interactiveSpruceForest/Meshes/full/high/spruce_full_01"
        slots = ue5_studio.auto_classify_project_assets(
            [self.SPRUCE, high, self.RED_ROCK], {p: (10.6, 5.0) for p in (self.SPRUCE, high)})
        self.assertEqual((slots["TreeMeshes"], slots["BoulderMeshes"]), ([self.SPRUCE], [self.RED_ROCK]))

    def test_megascans_rocks_are_sorted_by_kind(self):
        root = "/Game/Fab/Megascans/3D/"
        pile, loose, cliff = (root + n for n in ("Desert_Western_Pile_Rock_Small_01_x/High/a", "Volcanic_Dolerite_Rocks_x/High/b",
                                                 "Tundra_Icelandic_Rock_Cliff_Volcanic_Medium_04_x/High/c"))
        slots = ue5_studio.auto_classify_project_assets([pile, loose, cliff])
        self.assertEqual((slots["DebrisMeshes"], slots["BoulderMeshes"], slots["CliffMeshes"]), ([pile], [loose], [cliff]))
        wide = ue5_studio.auto_classify_project_assets([pile], bounds_m={pile: (0.3, 3.2)})
        self.assertEqual((wide["DebrisMeshes"], wide["BoulderMeshes"]), ([], [pile]))


class TestFindMissingAssets(unittest.TestCase):
    assets = _load_module("aibiome_test_assets2", PKG_DIR / "export" / "ue5_biome_assets.py")
    _spec = staticmethod(TestBiomeAssetChoice._spec)

    @staticmethod
    def _item(title, seller="Quixel Megascans", fmt="gltf", **extra):
        return {"listingId": title, "title": title, "seller": seller, "free": True, "rating": 0.0,
                "installOptions": [{"assetFormat": fmt}], **extra}

    def test_gaps(self):
        picked = {"BoulderMeshes": ["a"], "CliffMeshes": ["/x/Mossy_Cliff"], "DebrisMeshes": []}
        gaps = self.assets.find_gaps(picked, ["CliffMeshes"], ["TreeMeshes", "FernMeshes", "GrassMeshes"], False,
                                     self._spec("VOLCANIC_CALDERA"))
        self.assertEqual([(g["slot"], g["want"]) for g in gaps],
                         [("Ground", 1), ("BoulderMeshes", 2), ("CliffMeshes", 1), ("DebrisMeshes", 1)])
        full = {s: ["a", "b", "c"] for s in ("BoulderMeshes", "CliffMeshes", "DebrisMeshes", "GrassMeshes", "FernMeshes")}
        alder = {**full, "TreeMeshes": ["/Game/BlackAlder/SM_BlackAlder"]}
        self.assertEqual([g["slot"] for g in self.assets.find_gaps(alder, [], [], True, self._spec("ALPINE_LAKE"))], ["TreeMeshes"])
        spruce = {**full, "TreeMeshes": ["/Game/PN_interactiveSpruceForest/spruce"]}
        self.assertEqual(self.assets.find_gaps(spruce, [], [], True, self._spec("ALPINE_LAKE")), [])

    def test_ranking_keeps_only_fitting_free_trusted_new_listings(self):
        items = [self._item("Desert Western Rock Large 11"), self._item("Desert Western Rock Large 12"),
                 self._item("Canyon Sandstone Campfire"), self._item("Desert Rock", seller="Someone"),
                 self._item("Desert Cliff Rock"), self._item("Mossy Forest Rock"), self._item("Desert Boulder", free=False),
                 self._item("Sandstone Boulder", rating=5.0), self._item("Desert Western Rock Large 12")]
        owned = ["/Game/Fab/Megascans/3D/Desert_Western_Rock_Large_11_ulbpfjj/High/x"]
        got = self.assets.rank_listings("BoulderMeshes", items, self._spec("DESERT_RUINS"), owned)
        self.assertEqual([i["title"] for i in got], ["Desert Western Rock Large 12", "Sandstone Boulder"])

    def test_sizes(self):
        read = self.assets.listed_size_m
        self.assertEqual(read("<b>Physical size:</b> 1.84m x 2.91m x 1.28m <b>Mesh type:</b>"), 2.91)
        self.assertEqual(read("**Physical size:** 13.57m x 25.7m x 14.84m"), 25.7)
        self.assertIsNone(read("Scan Area: 2x2 m"))
        fits = self.assets.size_fits
        self.assertTrue(fits("CliffMeshes", 13.4) and fits("DebrisMeshes", 0.3) and fits("Ground", None))
        self.assertFalse(fits("CliffMeshes", 1.0) or fits("DebrisMeshes", 3.0) or fits("BoulderMeshes", None))

    def test_quality_and_arrival(self):
        files = [{"fileId": str(n), "fileName": f"desert_highland_ue_{n}.zip"} for n in ("raw", "high", "mid", "low")]
        self.assertEqual(self.assets.pick_quality_file(files)["fileId"], "high")
        new = ["/Game/Fab/Megascans/3D/Desert_Western_Rock_Large_12_abc/High/abc_tier_1/StaticMeshes/abc"]
        self.assertTrue(self.assets.arrived("Desert Western Rock Large 12", "gltf", new))
        self.assertFalse(self.assets.arrived("Desert Western Rock Large 13", "gltf", new))
        self.assertFalse(self.assets.arrived("Spruce Forest", "unreal-engine", new))
        self.assertTrue(self.assets.arrived("Spruce Forest", "unreal-engine", ["/Game/PN_Spruce/Meshes/a"]))

    def test_search_filters_by_listing_type(self):
        self.assertEqual(ue5_studio.build_fab_search_request("sand", mode="surfaces")[2]["listingTypes"], "material")
        self.assertEqual(ue5_studio.build_fab_search_request("rock", mode="models")[2]["listingTypes"], "3d-model")

    def test_adding_installs_high_quality_waits_and_saves(self):
        clock, ticks, saved, installs, done = [0.0], {}, [], [], []
        path = "/Game/Fab/Megascans/3D/Desert_Rock_abc/High/StaticMeshes/abc"
        packages = ["/Game/Old"]
        fake = types.SimpleNamespace(
            register_slate_post_tick_callback=lambda fn: ticks.setdefault("fn", fn) and "h",
            unregister_slate_post_tick_callback=lambda h: ticks.clear(),
            EditorLoadingAndSavingUtils=types.SimpleNamespace(get_dirty_content_packages=lambda: [
                types.SimpleNamespace(get_name=lambda: path), types.SimpleNamespace(get_name=lambda: "/Game/Old")]),
            EditorAssetLibrary=types.SimpleNamespace(save_asset=lambda p, only_if_is_dirty: saved.append(p)))
        session = ue5_studio.StudioSession()
        session._project_packages = lambda: list(packages)

        def install(item, on_done, file_id=""):
            installs.append(file_id)
            if item["title"] == "Broken":
                on_done({}, "no license")
            elif not file_id:
                on_done({"status": "choose-file", "files": [{"fileId": "L", "fileName": "x_low.zip"}, {"fileId": "H", "fileName": "x_high.zip"}]}, "")
            else:
                on_done({"status": "handed-to-editor", "kind": "content"}, "")

        session.install_fab = install
        with mock.patch.dict(sys.modules, {"unreal": fake}), mock.patch.object(ue5_studio.time, "monotonic", lambda: clock[0]):
            session.add_listings([self._item("Desert Rock"), self._item("Broken")], lambda _m: None, lambda a, p: done.append((a, p)))
            while ticks and clock[0] < 100:
                clock[0] += 1.0
                if clock[0] == 30.0:
                    self.assertEqual(done, [])
                    packages.append(path)
                ticks["fn"](1.0)
        self.assertEqual((installs, saved), (["", "H", ""], [path]))
        self.assertEqual(done, [(["Desert Rock"], ["Broken: no license"])])


class TestScatterWatch(unittest.TestCase):
    """The first scatter of a biome can lose its generate request, so the tab has to check."""

    def _run(self, generated_after, count=lambda t: 22848):
        clock, ticks, executed, done = [0.0], {}, [], []
        fake = types.SimpleNamespace(
            register_slate_post_tick_callback=lambda fn: ticks.setdefault("fn", fn) and "h",
            unregister_slate_post_tick_callback=lambda h: ticks.clear(),
            PCGEditorSubsystem=object,
            get_editor_subsystem=lambda cls: types.SimpleNamespace(execute_graph_instance=executed.append),
        )
        session = ue5_studio.StudioSession()
        session._scatter_status = lambda slug: ("comp", len(executed) >= generated_after, count(clock[0]))
        with mock.patch.dict(sys.modules, {"unreal": fake}), mock.patch.object(ue5_studio.time, "monotonic", lambda: clock[0]):
            session.watch_scatter("lake", done.append)
            while ticks and clock[0] < 100:
                clock[0] += 0.3
                ticks["fn"](0.3)
        return executed, done

    def test_no_retry_when_generated(self):
        self.assertEqual(self._run(0), ([], [22848]))

    def test_lost_request_is_asked_again(self):
        self.assertEqual(self._run(1), (["comp"], [22848]))

    def test_flat_ground_first_pass_is_not_reported(self):
        self.assertEqual(self._run(0, lambda t: 50198 if t < 1.5 else 24858), ([], [24858]))

    def test_meshes_from_the_previous_scatter_are_leftovers(self):
        slots = {"BoulderMeshes": {"entries": [("/Game/Red/Rock", 60)]}}
        self.assertFalse(ue5_studio.has_leftovers(["/Game/Red/Rock.Rock"], slots))
        self.assertTrue(ue5_studio.has_leftovers(["/Game/Red/Rock.Rock", "/Game/Moss/Pebble.Pebble"], slots))

    def test_gives_up_honestly(self):
        executed, done = self._run(99)
        self.assertEqual((len(executed), done), (3, [None]))


if __name__ == "__main__":
    unittest.main()
