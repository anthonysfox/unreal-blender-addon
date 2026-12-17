"""Blender 5.0 UI panel, scene properties, and extension preferences for AI Biome Composer."""

from __future__ import annotations

import os
import textwrap

import bpy

from .core.ai_client import DEFAULT_VERCEL_BASE_URL, DEFAULT_VERCEL_MODEL, RECOMMENDED_MODELS
from .export.ue5_format import slugify_biome_name


class AIBiomePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    api_key: bpy.props.StringProperty(
        name="Vercel AI Gateway API Key",
        description="Your Vercel AI Gateway API key (stored locally in Blender preferences)",
        default="",
        subtype="PASSWORD",
    )
    model: bpy.props.EnumProperty(
        name="Model",
        description="Model routed through Vercel AI Gateway (provider/model-name)",
        items=RECOMMENDED_MODELS,
        default=DEFAULT_VERCEL_MODEL,
    )
    custom_model: bpy.props.StringProperty(
        name="Custom Model Override",
        description="Optional exact Vercel AI Gateway model ID like 'anthropic/claude-opus-4' or 'xai/grok-3'",
        default="",
    )
    base_url: bpy.props.StringProperty(
        name="Gateway Base URL",
        description="OpenAI-compatible base URL (defaults to Vercel AI Gateway: https://ai-gateway.vercel.sh/v1)",
        default=DEFAULT_VERCEL_BASE_URL,
    )
    request_timeout: bpy.props.IntProperty(
        name="Request Timeout (s)",
        description="Max seconds to wait for AI model responses (use 120-180s for slower reasoning models like Gemini 2.5 Pro)",
        default=120,
        min=30,
        max=300,
    )

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        layout.prop(self, "api_key")
        layout.prop(self, "model")
        layout.prop(self, "custom_model")
        layout.prop(self, "base_url")
        layout.prop(self, "request_timeout")

        row = layout.row(align=True)
        row.operator("aibiome.test_connection", icon="CHECKMARK")
        row.operator("aibiome.uninstall", text="Uninstall Extension", icon="TRASH")

        if not getattr(bpy.app, "online_access", True):
            box = layout.box()
            box.label(text="Online access is disabled in Blender.", icon="ERROR")
            box.label(text="Enable: Preferences > System > Network > Allow Online Access")


class AIBiomeSceneProperties(bpy.types.PropertyGroup):
    style_mode: bpy.props.EnumProperty(
        name="Style",
        description="Toggle between Photoreal PBR realism and Stylized painterly environments",
        items=(
            ("PHOTOREAL", "Photoreal", "Real Poly Haven PBR maps, 3D photogrammetry scans, botanical cutout leaves, HDRI skies"),
            ("STYLIZED", "Stylized", "Painterly color bands, sculpted canopies, clean graphic silhouettes"),
        ),
        default="PHOTOREAL",
    )
    performance_tier: bpy.props.EnumProperty(
        name="Performance",
        description="Balance viewport responsiveness, texture resolution, and final render detail",
        items=(
            ("FAST", "Fast", "1K PBR textures, lightweight viewport (112 grid, 45% density), fast renders"),
            ("BALANCED", "Balanced", "2K PBR textures, smooth viewport (144 grid, 70% density), 256 render grid"),
            ("CINEMATIC", "Cinematic", "2K PBR + 2K 3D models, high-detail viewport (180 grid) & 320 hero renders"),
        ),
        default="BALANCED",
    )
    use_polyhaven_assets: bpy.props.BoolProperty(
        name="Real PBR & 3D Scans",
        description="Auto-curate & download free CC0 PBR textures (Poly Haven + ambientCG) and 3D photogrammetry models from Poly Haven",
        default=True,
    )
    use_real_hdri: bpy.props.BoolProperty(
        name="Real 360° HDRI",
        description="Auto-curate & download a matching 360-degree Poly Haven HDRI sky in Photoreal mode",
        default=True,
    )
    auto_optimize_render: bpy.props.BoolProperty(
        name="Optimize Render",
        description="Auto-tune Cycles/EEVEE adaptive sampling, denoising, light bounces, and volumetric step rates",
        default=True,
    )
    prompt: bpy.props.StringProperty(
        name="Prompt",
        description="Describe any environment: terrain, geology, vegetation or landmarks, time of day, and atmospheric mood",
        default="Sunlit canyon plateau and mountain ridge at golden hour with layered rock cliffs, weathered boulders, sparse scrub, and crisp atmospheric depth",
    )
    relight_prompt: bpy.props.StringProperty(
        name="Relight Mood",
        description="Optional lighting-only prompt for Relight Atmosphere (falls back to main Prompt if empty)",
        default="",
    )
    reference_image: bpy.props.StringProperty(
        name="Ref 1 (Mood)",
        description="Primary reference photo for mood, lighting direction, atmosphere, and Vision Critique",
        default="",
        subtype="FILE_PATH",
    )
    reference_image_2: bpy.props.StringProperty(
        name="Ref 2 (Style)",
        description="Optional second reference photo for color palette, terrain geology, or art direction",
        default="",
        subtype="FILE_PATH",
    )
    reference_image_3: bpy.props.StringProperty(
        name="Ref 3 (Props)",
        description="Optional third reference photo for hero landmarks, rock formations, or vegetation style",
        default="",
        subtype="FILE_PATH",
    )
    auto_fetch_reference_photo: bpy.props.BoolProperty(
        name="Auto-Fetch Reference Photo (Wikimedia)",
        description=(
            "When fewer than 3 reference images are set, download 1 real-world landscape photo matching the prompt "
            "from Wikimedia Commons and use it for generation and Vision Critique (used only as AI reference input)"
        ),
        default=False,
    )
    last_auto_reference_path: bpy.props.StringProperty(
        name="Last Auto-Fetched Reference Photo",
        description="Internal: Wikimedia photo fetched during the last generation, reused by Vision Critique & Polish",
        default="",
        options={"HIDDEN"},
    )
    builtin_preset: bpy.props.EnumProperty(
        name="Preset",
        description="Offline procedural biome presets (no API key required)",
        items=(
            ("BASALT_CANYON", "Misty Basalt Canyon", "Terraced dark basalt canyon at golden hour"),
            ("ALPINE_LAKE", "Alpine Lake Dawn", "Snow-capped alpine ridges, conifers, and crisp mountain lake"),
            ("DESERT_RUINS", "Sun-Baked Desert Ruins", "Wind-sculpted dunes with ancient weathered pillars"),
            ("VOLCANIC_CALDERA", "Volcanic Obsidian Caldera", "Jagged obsidian ridges over glowing lava pools"),
            ("AUTUMN_RIVER_VALLEY", "Autumn River Valley", "Broadleaf autumn valley split by a misty river and footpath"),
            ("BLACK_SAND_COAST", "Icelandic Black-Sand Coast", "Basalt sea cliffs, sea stacks, and dark volcanic beach"),
            ("WINTER_TAIGA_RIDGE", "Winter Taiga Ridge", "Snow-blanketed spruce ridge over slate crags and frozen tarn"),
            ("PNW_OLD_GROWTH", "Pacific Northwest Old-Growth", "Mossy old-growth conifers along a misty forest creek"),
            ("RED_ROCK_CANYON", "Red Rock Sandstone Canyon", "Stepped terracotta mesas and talus over a narrow creek"),
            ("GOLDEN_SAVANNA", "Golden Acacia Savanna", "Rolling dry grasslands with granite kopjes and wide acacias"),
            ("MEDITERRANEAN_COAST", "Mediterranean Limestone Coast", "Sun-bleached limestone bluffs, olive trees, and turquoise water"),
            ("TROPICAL_JUNGLE_GORGE", "Tropical Jungle Gorge", "Misty tropical river gorge with dense emerald broadleaf canopy"),
        ),
        default="BASALT_CANYON",
    )
    use_size_override: bpy.props.BoolProperty(
        name="Override Size",
        description="Force a specific terrain footprint size in meters",
        default=False,
    )
    terrain_size_override: bpy.props.FloatProperty(
        name="Size (m)",
        description="Terrain width and depth in meters",
        default=140.0,
        min=20.0,
        max=400.0,
    )
    randomize_seed: bpy.props.BoolProperty(
        name="Randomize Seed",
        description="Use a fresh random seed on each generation",
        default=True,
    )
    seed: bpy.props.IntProperty(
        name="Seed",
        description="Terrain and scatter seed when Randomize Seed is off",
        default=42,
        min=0,
        max=99999,
    )
    create_camera: bpy.props.BoolProperty(
        name="Frame Camera",
        description="Create/update AI_Biome_Camera automatically positioned above the terrain",
        default=True,
    )
    is_busy: bpy.props.BoolProperty(
        name="Busy",
        default=False,
    )
    status_message: bpy.props.StringProperty(
        name="Status",
        default="Ready.",
    )
    last_biome_name: bpy.props.StringProperty(
        name="Last Biome Name",
        default="",
    )
    last_mood_summary: bpy.props.StringProperty(
        name="Last Mood Summary",
        default="",
    )
    last_critique_notes: bpy.props.StringProperty(
        name="Last AI Vision Critique",
        default="",
    )
    last_spec_json: bpy.props.StringProperty(
        name="Last Spec JSON",
        default="",
    )
    camera_presets_json: bpy.props.StringProperty(
        name="Scored Camera Presets JSON",
        description="Serialized Top-3 scored camera compositions for Cycle Camera",
        default="",
    )
    active_camera_index: bpy.props.IntProperty(
        name="Active Camera Preset Index",
        default=0,
        min=0,
        max=10,
    )
    ue5_resolution: bpy.props.EnumProperty(
        name="Resolution",
        description="UE5 Landscape heightmap resolution (Epic-recommended sizes, 63x63-quad sections, 2x2 per component)",
        items=[
            ("505", "505 \u00d7 505", "4x4 components - fast iteration"),
            ("1009", "1009 \u00d7 1009", "8x8 components - UE5 recommended default"),
            ("2017", "2017 \u00d7 2017", "16x16 components - highest detail"),
        ],
        default="1009",
    )
    ue5_export_dir: bpy.props.StringProperty(
        name="Export Directory",
        description="Root folder for UE5 packs; each export goes into a <biome_slug> subfolder ('//' = next to the .blend)",
        subtype="DIR_PATH",
        default="//ue5_exports/",
    )
    ue5_last_import_script: bpy.props.StringProperty(
        name="Last UE5 Import Script",
        description="Path of import_to_unreal.py in the most recent UE5 pack export",
        default="",
        options={"HIDDEN"},
    )
    ue5_last_export_report: bpy.props.StringProperty(
        name="Last UE5 Export",
        description="Landscape import values from the most recent UE5 pack export",
        default="",
        options={"HIDDEN"},
    )


class AIBIOME_PT_main_panel(bpy.types.Panel):
    bl_label = "AI Biome Composer"
    bl_idname = "AIBIOME_PT_main_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI Biome"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        props = context.scene.ai_biome
        addon = context.preferences.addons.get(__package__)
        prefs = addon.preferences if addon else None
        has_key = bool(prefs and prefs.api_key.strip())

        if not has_key:
            warn = layout.box()
            warn.label(text="Set Vercel AI Key in Add-on Prefs", icon="KEYINGSET")
            warn.label(text="(Or test offline with Presets below)")

        # Style, Real PBR Assets & Performance LOD box
        style_box = layout.box()
        style_box.label(text="Art Style, Real PBR & LOD", icon="SHADING_RENDERED")
        s_row = style_box.row(align=True)
        s_row.prop(props, "style_mode", expand=True)
        perf_row = style_box.row(align=True)
        perf_row.prop(props, "performance_tier", expand=True)

        if props.style_mode == "PHOTOREAL":
            ph_row = style_box.row(align=True)
            ph_row.prop(props, "use_polyhaven_assets")
            ph_row.prop(props, "use_real_hdri")

        opt_sub = style_box.row(align=True)
        opt_sub.prop(props, "auto_optimize_render")
        if props.last_biome_name:
            reapply_col = opt_sub.row()
            reapply_col.enabled = not props.is_busy
            reapply_col.operator("aibiome.apply_style_quality", text="Re-Apply", icon="FILE_REFRESH")

        # Prompt & Vercel AI Generation box
        gen_box = layout.box()
        gen_box.label(text="Vercel AI Environment Prompt", icon="WORLD_DATA")
        gen_box.prop(props, "prompt", text="")
        gen_box.prop(props, "reference_image", text="Ref 1 (Mood)")
        auto_row = gen_box.row(align=True)
        auto_row.prop(props, "auto_fetch_reference_photo", icon="URL")
        if props.auto_fetch_reference_photo and props.last_auto_reference_path:
            gen_box.label(text=f"Auto ref: {os.path.basename(props.last_auto_reference_path)}", icon="IMAGE_DATA")
        if props.reference_image.strip() or props.reference_image_2.strip():
            gen_box.prop(props, "reference_image_2", text="Ref 2 (Style)")
        if props.reference_image_2.strip() or props.reference_image_3.strip():
            gen_box.prop(props, "reference_image_3", text="Ref 3 (Props)")

        opt_row = gen_box.row(align=True)
        opt_row.prop(props, "randomize_seed")
        opt_row.prop(props, "create_camera")

        if not props.randomize_seed:
            gen_box.prop(props, "seed")

        size_row = gen_box.row(align=True)
        size_row.prop(props, "use_size_override")
        sub_size = size_row.row()
        sub_size.enabled = props.use_size_override
        sub_size.prop(props, "terrain_size_override", text="")

        action_col = gen_box.column(align=True)
        action_col.enabled = not props.is_busy
        btn = action_col.row()
        btn.scale_y = 1.35
        btn.operator(
            "aibiome.generate",
            text="Working..." if props.is_busy else "Generate Biome (Vercel AI)",
            icon="SHADERFX",
        )

        # AI Vision Critique & Auto-Polish box
        if props.last_biome_name:
            vis_box = layout.box()
            vis_box.label(text="AI Vision Critique & Polish", icon="HIDE_OFF")
            v_btn = vis_box.row()
            v_btn.scale_y = 1.2
            v_btn.enabled = not props.is_busy
            v_btn.operator("aibiome.vision_polish", text="Inspect Render & Auto-Polish", icon="RENDER_STILL")
            if props.last_critique_notes:
                for line in textwrap.wrap(props.last_critique_notes, width=36)[:4]:
                    vis_box.label(text=line)

        # Relight box
        relight_box = layout.box()
        relight_box.label(text="Relight Current Environment", icon="LIGHT_SUN")
        relight_box.prop(props, "relight_prompt", text="")
        r_row = relight_box.row()
        r_row.enabled = not props.is_busy
        r_row.operator("aibiome.relight", text="Relight Atmosphere (Vercel AI)", icon="OUTLINER_OB_LIGHT")

        # Offline Presets
        preset_box = layout.box()
        preset_box.label(text="Instant Offline Presets", icon="PRESET")
        p_row = preset_box.row(align=True)
        p_row.prop(props, "builtin_preset", text="")
        p_row.operator("aibiome.apply_preset", text="Apply", icon="PLAY")

        # Active biome controls
        if props.last_biome_name:
            info_box = layout.box()
            info_box.label(text=props.last_biome_name, icon="RNDCURVE")
            if props.last_mood_summary:
                for line in textwrap.wrap(props.last_mood_summary, width=36)[:3]:
                    info_box.label(text=line)

            ctrl_row = info_box.row(align=True)
            ctrl_row.operator("aibiome.shuffle_seed", text="New Seed", icon="FILE_REFRESH")
            ctrl_row.operator("aibiome.view_camera", text="Camera", icon="CAMERA_DATA")
            ctrl_row.operator("aibiome.cycle_camera", text="Cycle Camera", icon="LOOP_FORWARDS")

            tog_row = info_box.row(align=True)
            fog_op = tog_row.operator("aibiome.toggle_helper", text="Fog", icon="VOLUME_DATA")
            fog_op.object_name = "AI_Biome_Fog_Domain"
            gobo_op = tog_row.operator("aibiome.toggle_helper", text="Cloud Gobo", icon="MOD_MASK")
            gobo_op.object_name = "AI_Biome_Cloud_Gobo"

        io_row = layout.row(align=True)
        io_row.operator("aibiome.export_json", text="Export JSON", icon="EXPORT")
        io_row.operator("aibiome.import_json", text="Import JSON", icon="IMPORT")
        io_row.operator("aibiome.clear", text="", icon="TRASH")

        if props.status_message:
            status_row = layout.row()
            icon = "TIME" if props.is_busy else "INFO"
            status_row.label(text=props.status_message[:64], icon=icon)


class AIBIOME_PT_ue5_export(bpy.types.Panel):
    bl_label = "Unreal Engine 5 Export"
    bl_idname = "AIBIOME_PT_ue5_export"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI Biome"
    bl_parent_id = "AIBIOME_PT_main_panel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        props = context.scene.ai_biome
        layout.prop(props, "ue5_resolution")
        layout.prop(props, "ue5_export_dir", text="Directory")
        slug = slugify_biome_name(props.last_biome_name)
        target = layout.row()
        target.enabled = False
        target.label(text=f"\u2192 {props.ue5_export_dir.rstrip('/').rstrip(chr(92))}/{slug}/", icon="FILE_FOLDER")

        row = layout.row()
        row.scale_y = 1.3
        row.enabled = bpy.data.objects.get("AI_Biome_Terrain") is not None and not props.is_busy
        row.operator("aibiome.export_ue5_pack", text="Export UE5 Pack", icon="EXPORT")

        if props.ue5_last_import_script:
            box = layout.box()
            box.label(text="In Unreal: Tools > Execute Python Script...", icon="INFO")
            box.label(text="pick import_to_unreal.py in the pack folder,")
            box.label(text="or paste this into the Output Log Cmd box:")
            box.operator("aibiome.copy_ue5_import_command", text="Copy Unreal Import Command", icon="COPYDOWN")
        if props.ue5_last_export_report:
            box = layout.box()
            box.label(text="Manual import values (not needed with the script):", icon="PREFERENCES")
            for line in props.ue5_last_export_report.splitlines():
                box.label(text=line)


UI_CLASSES = (
    AIBiomePreferences,
    AIBiomeSceneProperties,
    AIBIOME_PT_main_panel,
    AIBIOME_PT_ue5_export,
)
