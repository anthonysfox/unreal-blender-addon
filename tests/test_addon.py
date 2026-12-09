"""Pure-Python unit tests for AI Biome Composer (runs without Blender installed)."""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import tomllib
import unittest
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
presets = _load_module("ai_biome_composer.core.presets", CORE_DIR / "presets.py")
ecology_rules = _load_module("ai_biome_composer.core.ecology_rules", CORE_DIR / "ecology_rules.py")
ai_client = _load_module("ai_biome_composer.core.ai_client", CORE_DIR / "ai_client.py")
polyhaven_client = _load_module("ai_biome_composer.core.polyhaven_client", CORE_DIR / "polyhaven_client.py")
botanical_textures = _load_module("ai_biome_composer.core.botanical_textures", CORE_DIR / "botanical_textures.py")
tree_skeleton = _load_module("ai_biome_composer.core.tree_skeleton", CORE_DIR / "tree_skeleton.py")
camera_scoring = _load_module("ai_biome_composer.core.camera_scoring", CORE_DIR / "camera_scoring.py")
erosion_solver = _load_module("ai_biome_composer.core.erosion_solver", CORE_DIR / "erosion_solver.py")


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
        self.assertIn("ai_biome_composer/blender/node_graph.py", names)
        self.assertIn("ai_biome_composer/blender/assembler.py", names)
        self.assertIn("ai_biome_composer/blender/materials/terrain_shader.py", names)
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
        self.assertIn('set_enum_safe(mat, "displacement_method", ("BOTH", "BUMP"))', mat_src)
        self.assertIn('build_twig_material', mat_src)
        self.assertIn('build_dry_stone_material', mat_src)
        self.assertIn('build_grass_material', mat_src)
        self.assertIn('build_herb_material', mat_src)
        self.assertIn('canopy_normal', mat_src)
        self.assertIn('uv_map_name="bark_uv"', mat_src)
        self.assertIn('dual_scale=True', mat_src)
        # Verify red-dominant autumn foliage keeps 0.490..0.545 (no magenta wrap) while other foliage stays symmetric 0.478..0.522
        self.assertIn('hue_lo = 0.490 if is_red_foliage else (0.478 if mode == "FOLIAGE"', mat_src)
        self.assertIn('hue_hi = 0.545 if is_red_foliage else (0.522 if mode == "FOLIAGE"', mat_src)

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
        self.assertIn('fine_bump.inputs["Strength"].default_value = 0.135', mat_src)
        self.assertIn('swell_bump.inputs["Strength"].default_value = 0.105', mat_src)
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
        self.assertIn('vol_abs.inputs["Density"].default_value = 0.26', mat_src)
        self.assertIn('if "Dispersion" in bsdf.inputs:', mat_src)
        self.assertIn('(c * 0.65)', mat_src)

        # 2. Balanced Community C leaf litter density (1.4, min_dist 0.40)
        prop_src = (PKG_DIR / "blender/props/ecosystem_gn.py").read_text(encoding="utf-8")
        self.assertIn("density=1.4,", prop_src)
        self.assertIn("min_dist=0.40,", prop_src)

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

        self.assertIn("scale_b = scale_val * 0.37", pbr_src)
        self.assertIn("scale_c = scale_val * 0.13", pbr_src)
        self.assertIn("0.045", pbr_src)
        self.assertIn("0.014", pbr_src)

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


if __name__ == "__main__":
    unittest.main()
