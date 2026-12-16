"""AI Biome Composer Studio: dockable Unreal Editor tab (Editor Utility Widget + Tools menu entry).

Run inside the Unreal Editor (Output Log, ``Cmd``):

    py "C:/path/to/ai_biome_composer/export/ue5_studio_ui.py"                    open the tab
    py "C:/path/to/ai_biome_composer/export/ue5_studio_ui.py" --rebuild          force a widget rebuild
    py "C:/path/to/ai_biome_composer/export/ue5_studio_ui.py" --verify           open + self-test
    py "C:/path/to/ai_biome_composer/export/ue5_studio_ui.py" --verify --scatter ... including a PCG re-scatter
    py "C:/path/to/ai_biome_composer/export/ue5_studio_ui.py" --install-startup  keep the menu entry after a restart

``--verify`` writes ``<Project>/Saved/AIBiome/studio_verify.json`` and ``studio_preview.png``.

How it fits together:
  * ``build_layout()`` describes the whole widget tree as plain data; ``ensure_widget_blueprint`` turns it into
    ``/Game/AIBiome/UI/EUW_AIBiomeComposer`` and only rebuilds it when the layout hash changes.
  * The asset holds no graph logic. ``StudioUI`` binds Python callables to the live widget instance, and a light
    Slate tick re-binds when Unreal recreates that instance (map change, recompile, tab reopened).
  * Unreal references Python delegate proxies weakly, so ``StudioUI`` must hold on to every bound delegate
    wrapper; otherwise the buttons go dead at the next garbage collection.

Everything above the "Unreal side" banner is plain Python (unit-tested without Unreal).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import statistics
import sys
import time
import traceback
import types
from pathlib import Path
from typing import Any, Callable, Iterator

STUDIO_UI_VERSION = "4"
EUW_FOLDER = "/Game/AIBiome/UI"
EUW_NAME = "EUW_AIBiomeComposer"
EUW_ASSET_PATH = f"{EUW_FOLDER}/{EUW_NAME}"
LAYOUT_TAG = "AIBiomeStudioLayout"
TAB_TITLE = "AI Biome Composer Studio"

MENU_NAME = "LevelEditor.MainMenu.Tools"
MENU_SECTION = "AIBiomeComposer"
MENU_ENTRY = "AIBiomeComposerStudio"

MODULE_NAME = "aibiome_studio_ui"
RUNTIME_NAME = "aibiome_studio_runtime"
STARTUP_BEGIN = "# >>> AI Biome Composer Studio"
STARTUP_END = "# <<< AI Biome Composer Studio"

API_KEY_ENV = "AI_BIOME_API_KEY"
FAB_ROW_COUNT = 12
BODY_FONT_SIZE = 10
HEADING_FONT_SIZE = 13
PROFILE_SAMPLES = 9
PROFILE_WARMUP = 6

TABS = (("generate", "Generate"), ("fab", "Fab Assets"), ("lookdev", "Scatter & Lookdev"))
PRESETS = ("ALPINE_LAKE", "BASALT_CANYON", "DESERT_RUINS", "VOLCANIC_CALDERA")
RESOLUTIONS = ("505", "1009", "2017")
TIERS = ("FAST", "BALANCED", "CINEMATIC")
FAB_MODES = (
    ("Free UE Packs", "free_packs"),
    ("Megascans 3D Plants", "megascans_gltf"),
    ("My Fab Library", "my_library"),
)

# key, label, hard min, hard max, slider min, slider max, step
SLIDERS = (
    ("density_scale", "Scatter density", 0.0, 10.0, 0.0, 3.0, 0.05),
    ("ground_tiling", "Ground tiling", 0.0, 1.0, 0.0005, 0.02, 0.0001),
    ("path_tiling", "Path tiling", 0.0, 1.0, 0.0005, 0.02, 0.0001),
    ("texture_tint_strength", "Texture tint", 0.0, 1.0, 0.0, 1.0, 0.01),
    ("water_roughness", "Water roughness", 0.0, 1.0, 0.0, 0.5, 0.005),
    ("water_opacity", "Water opacity", 0.0, 1.0, 0.0, 1.0, 0.01),
    ("water_ripple_strength", "Water ripples", 0.0, 10.0, 0.0, 1.0, 0.01),
    ("sun_pitch", "Sun pitch", -90.0, 90.0, -90.0, 0.0, 0.5),
    ("sun_intensity", "Sun intensity", 0.0, 200000.0, 0.0, 20.0, 0.1),
    ("fog_density", "Fog density", 0.0, 10.0, 0.0, 0.05, 0.0005),
    ("wind_strength", "Wind strength", 0.0, 100.0, 0.0, 2.0, 0.01),
)
SCATTER_ONLY_KEYS = ("density_scale",)

# Button widget name -> StudioUI method. Tab and Fab row buttons are bound by index.
BUTTON_HANDLERS = {
    "btn_generate": "on_generate",
    "btn_search": "on_search",
    "btn_choice_install": "on_choice_install",
    "btn_choice_cancel": "on_choice_cancel",
    "btn_discover": "on_discover",
    "btn_scan": "on_scan",
    "btn_apply": "on_apply",
    "btn_scatter": "on_rescatter",
    "btn_profile": "on_profile",
}


def _load_sibling(file_name: str, mod_name: str) -> Any:
    path = Path(__file__).resolve().parent / file_name
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# --- layout -----------------------------------------------------------------

def _node(cls: str, name: str = "", *children: dict[str, Any], slot: dict[str, Any] | None = None,
          **props: Any) -> dict[str, Any]:
    if cls in ("EditorUtilityComboBoxString", "EditorUtilitySpinBox"):
        props["control_font"] = BODY_FONT_SIZE
    return {"cls": cls, "name": name, "slot": slot or {}, "props": props, "children": list(children)}


def _text(text: str, name: str = "", *, slot: dict[str, Any] | None = None, **props: Any) -> dict[str, Any]:
    props.setdefault("font_size", BODY_FONT_SIZE)  # UMG's own default is far larger than editor text
    return _node("TextBlock", name, slot=slot, text=text, **props)


def _button(name: str, label: str, *, slot: dict[str, Any] | None = None, tooltip: str = "") -> dict[str, Any]:
    props = {"tooltip": tooltip} if tooltip else {}
    return _node("EditorUtilityButton", name, _text(label, f"{name}_label"), slot=slot, **props)


def _field(label: str, control: dict[str, Any], *, label_fill: float = 0.4) -> dict[str, Any]:
    control["slot"] = {"fill": 1.0 - label_fill, "valign": "center"}
    return _node("HorizontalBox", "",
                 _text(label, slot={"fill": label_fill, "valign": "center"}), control, slot={"pad": (0, 3, 0, 3)})


def _heading(text: str) -> dict[str, Any]:
    return _text(text, font_size=HEADING_FONT_SIZE, slot={"pad": (0, 10, 0, 4)})


def _note(text: str, name: str = "") -> dict[str, Any]:
    return _text(text, name, wrap=True, dim=True, slot={"pad": (0, 2, 0, 6)})


def slider_widget_name(key: str) -> str:
    return f"spin_{key}"


def _generate_tab() -> dict[str, Any]:
    return _node(
        "ScrollBox", "tab_generate",
        _heading("New biome"),
        _note("Describe a biome, or leave the prompt empty to use the preset."),
        _node("SizeBox", "", _node("EditorUtilityMultiLineEditableTextBox", "txt_prompt",
                                   hint="misty fjord with mossy boulders and birch"),
              min_height=72.0, slot={"pad": (0, 0, 0, 6)}),
        _field("Preset", _node("EditorUtilityComboBoxString", "cmb_preset")),
        _field("Resolution", _node("EditorUtilityComboBoxString", "cmb_resolution")),
        _field("Quality tier", _node("EditorUtilityComboBoxString", "cmb_tier")),
        _field("API key", _node("EditorUtilityEditableTextBox", "txt_api_key", password=True)),
        _note("", "txt_api_note"),
        _button("btn_generate", "Generate & Import Biome", slot={"pad": (0, 8, 0, 4)},
                tooltip="Builds the pack in the background, then imports it into the open level."),
        _note("Imports into the level that is open. A biome with the same name is replaced."),
    )


def _fab_row(index: int) -> dict[str, Any]:
    return _node(
        "HorizontalBox", f"fab_row_{index}",
        _node("VerticalBox", "",
              _text("", f"fab_title_{index}", wrap=True), _text("", f"fab_seller_{index}", dim=True, wrap=True),
              slot={"fill": 1.0, "valign": "center"}),
        _button(f"btn_fab_open_{index}", "View on Fab", slot={"pad": (6, 0, 0, 0), "valign": "center"}),
        _button(f"btn_fab_install_{index}", "Install", slot={"pad": (6, 0, 0, 0), "valign": "center"}),
        slot={"pad": (0, 4, 0, 4)}, hidden=True,
    )


def _fab_tab() -> dict[str, Any]:
    return _node(
        "VerticalBox", "tab_fab",
        _heading("Search Fab"),
        _field("Keywords", _node("EditorUtilityEditableTextBox", "txt_search", hint="fern, mossy boulder, birch")),
        _field("Source", _node("EditorUtilityComboBoxString", "cmb_fab_mode")),
        _button("btn_search", "Search Fab", slot={"pad": (0, 6, 0, 6)}),
        _node("VerticalBox", "box_choice",
              _text("", "txt_choice", wrap=True),
              _node("HorizontalBox", "",
                    _node("EditorUtilityComboBoxString", "cmb_choice", slot={"fill": 1.0, "valign": "center"}),
                    _button("btn_choice_install", "Install selected", slot={"pad": (6, 0, 0, 0)}),
                    _button("btn_choice_cancel", "Cancel", slot={"pad": (6, 0, 0, 0)})),
              slot={"pad": (0, 4, 0, 8)}, hidden=True),
        _node("ScrollBox", "scroll_results", *[_fab_row(i) for i in range(FAB_ROW_COUNT)], slot={"fill": 1.0}),
        _heading("Use what is in the project"),
        _button("btn_discover", "Auto-Discover & Scatter Project Assets", slot={"pad": (0, 2, 0, 4)},
                tooltip="Replaces the scatter's mesh list with every matching Static Mesh in the project."),
    )


def _lookdev_tab() -> dict[str, Any]:
    rows = []
    for key, label, low, high, slider_low, slider_high, step in SLIDERS:
        rows.append(_field(label, _node("EditorUtilitySpinBox", slider_widget_name(key), min=low, max=high,
                                        slider_min=slider_low, slider_max=slider_high, delta=step)))
    density, looks = rows[0], rows[1:]
    return _node(
        "ScrollBox", "tab_lookdev",
        _button("btn_scan", "Scan Active Level", slot={"pad": (0, 8, 0, 4)},
                tooltip="Reads the current materials, lighting, fog and wind into the sliders."),
        _note("Not scanned yet.", "txt_scan"),
        _heading("Lookdev"),
        *looks,
        _field("Apply when I release a slider", _node("EditorUtilityCheckBox", "chk_live", checked=True), label_fill=0.7),
        _button("btn_apply", "Apply Lookdev", slot={"pad": (0, 6, 0, 4)}),
        _heading("Scatter"),
        density,
        _button("btn_scatter", "Re-Scatter PCG", slot={"pad": (0, 6, 0, 4)},
                tooltip="Rebuilds at the density above with the meshes the scatter already uses. The editor pauses."),
        _heading("Performance"),
        _button("btn_profile", "Check FPS / GPU", slot={"pad": (0, 2, 0, 4)}),
        _note("No reading yet.", "txt_profile"),
    )


def build_layout() -> dict[str, Any]:
    """Return the complete widget tree as nested dicts; every node ends up with a unique name."""
    tab_bar = _node("HorizontalBox", "tab_bar",
                    *[_button(f"btn_tab_{key}", label, slot={"fill": 1.0, "pad": (2, 0, 2, 0)}) for key, label in TABS],
                    slot={"pad": (8, 8, 8, 4)})
    switcher = _node("WidgetSwitcher", "tabs", _generate_tab(), _fab_tab(), _lookdev_tab(),
                     slot={"fill": 1.0, "pad": (12, 4, 12, 4)})
    root = _node("VerticalBox", "studio_root", tab_bar, switcher,
                 _text("Ready.", "txt_status", wrap=True, slot={"pad": (12, 6, 12, 10)}),
                 _text("", "bind_token", hidden=True))
    for number, node in enumerate(iter_layout(root)):
        node["name"] = node["name"] or f"auto_{number}"
    return root


def iter_layout(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node["children"]:
        yield from iter_layout(child)


def layout_hash(layout: dict[str, Any]) -> str:
    raw = json.dumps([STUDIO_UI_VERSION, layout], sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# --- formatting and decisions -------------------------------------------------

def fab_mode_key(label: str) -> str:
    return dict(FAB_MODES).get(str(label), FAB_MODES[0][1])


def is_fab_url(url: str) -> bool:
    return str(url).startswith(("https://www.fab.com/", "https://fab.com/"))


def describe_listing(item: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (title, detail line, can install) for one normalized Fab result."""
    detail = [item.get("seller") or "Unknown seller"]
    if item.get("owned"):
        detail.append("in your library")
    elif item.get("free"):
        detail.append("free")
    options = [o for o in item.get("installOptions") or [] if isinstance(o, dict)]
    if options:
        detail.append(str(options[0].get("assetFormat") or ""))
        if options[0].get("distributionMethod") == "code_plugin":
            detail.append("plugin, needs an editor restart")
    else:
        detail.append(str(item.get("notInstallableReason") or "can't be installed from here"))
    return item.get("title") or "Untitled", "  |  ".join(d for d in detail if d), bool(options)


def format_choice(listing: dict[str, Any]) -> list[dict[str, Any]]:
    """Fab asks for a user decision when fbx comes first and converted-files is offered too."""
    options = [o for o in listing.get("installOptions") or [] if isinstance(o, dict)]
    if not options or options[0].get("assetFormat") != "fbx":
        return []
    return [o for o in options if o.get("assetFormat") in ("fbx", "converted-files")] \
        if any(o.get("assetFormat") == "converted-files" for o in options) else []


def interpret_install(response: dict[str, Any], title: str) -> tuple[str, list[dict[str, str]]]:
    """Return (status message, selectable files). Files are only returned for "choose-file"."""
    status = str(response.get("status") or "")
    if status == "choose-file":
        files = [{"fileId": str(f.get("fileId") or ""), "fileName": str(f.get("fileName") or "unnamed file")}
                 for f in response.get("files") or [] if isinstance(f, dict) and f.get("fileId")]
        if files:
            return f"{title} has {len(files)} files. Choose one to install.", files
        return f"Fab offered several files for {title} but listed none. Install it from its Fab page.", []
    if status == "handed-to-editor":
        if response.get("kind") == "plugin":
            return f"Downloading {title}. It is a plugin: the editor will ask to restart before it works.", []
        return f"Downloading {title}. Watch the editor notification, then re-scatter once it has imported.", []
    if status == "already-in-progress":
        return f"{title} is already downloading.", []
    return str(response.get("message") or f"Fab returned an unexpected reply for {title}: {response}"), []


def median_timings(samples: list[dict[str, Any]]) -> dict[str, float]:
    """One frame can be a hitch, so report the median of several."""
    keys = {key for sample in samples for key in sample}
    return {key: statistics.median(float(sample.get(key) or 0.0) for sample in samples) for key in keys}


def format_timings(timings: dict[str, Any]) -> str:
    frame = float(timings.get("frameMs") or 0.0)
    fps = f"{1000.0 / frame:.0f} FPS ({frame:.1f} ms)" if frame > 0.0 else "FPS unavailable"
    parts = []
    for key, label in (("gpuMs", "GPU"), ("renderThreadMs", "Render thread"), ("gameThreadMs", "Game thread")):
        value = float(timings.get(key) or 0.0)
        parts.append(f"{label} {value:.1f} ms" if value >= 0.05 else f"{label} not reported")
    busiest = max(float(timings.get(key) or 0.0) for key in ("gpuMs", "renderThreadMs", "gameThreadMs"))
    if frame > 2.0 * busiest > 0.0:
        parts.append("the editor is limiting the frame rate, not the scene")
    return "  |  ".join([fps, *parts])


def changed_sliders(values: dict[str, float], synced: dict[str, float]) -> dict[str, float]:
    """Only the sliders that moved since they last matched the level, so undone or outside edits are kept."""
    return {k: v for k, v in values.items() if k not in synced or abs(v - synced[k]) > 1e-7}


def merge_state(level_state: dict[str, Any], slider_values: dict[str, float]) -> dict[str, Any]:
    """Slider values win; everything without a slider keeps what the level has now."""
    merged = dict(level_state)
    merged.update({k: round(float(v), 6) for k, v in slider_values.items()})
    return merged


def bootstrap_code(script_path: str, call: str) -> str:
    """One-line Python that (re)loads this file as a lasting module, then runs ``call`` on it."""
    path = str(script_path).replace("\\", "/")
    return (f"import importlib.util as _u, sys; _s = _u.spec_from_file_location({MODULE_NAME!r}, {path!r}); "
            f"_m = _u.module_from_spec(_s); sys.modules[{MODULE_NAME!r}] = _m; _s.loader.exec_module(_m); _m.{call}")


def merge_startup_script(existing: str, script_path: str) -> str:
    """Add or replace our marked block in an init_unreal.py, leaving the rest of the file alone."""
    path = str(script_path).replace("\\", "/")
    block = "\n".join([
        STARTUP_BEGIN,
        "try:",
        f"    {bootstrap_code(path, 'register_menu()')}",
        "except Exception as _exc:",
        "    import unreal",
        "    unreal.log_warning(f'AI Biome Composer Studio menu not registered: {_exc}')",
        STARTUP_END,
    ])
    start, end = existing.find(STARTUP_BEGIN), existing.find(STARTUP_END)
    if start >= 0 and end > start:
        return existing[:start] + block + existing[end + len(STARTUP_END):]
    prefix = existing.rstrip("\n")
    return f"{prefix}\n\n{block}\n" if prefix else f"{block}\n"


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------

def _log(message: str, *, error: bool = False) -> None:
    import unreal

    (unreal.log_error if error else unreal.log)(f"[AI Biome Studio] {message}")


def _set_control_font(widget: Any, size: int) -> None:
    font = widget.get_editor_property("font")
    font.set_editor_property("size", float(size))
    widget.set_editor_property("font", font)


def _apply_props(unreal: Any, widget: Any, node: dict[str, Any], warnings: list[str]) -> None:
    props = node["props"]
    setters: dict[str, Callable[[Any], Any]] = {
        "text": lambda v: widget.set_text(v),
        "hint": lambda v: widget.set_hint_text(v),
        "checked": lambda v: widget.set_is_checked(v),
        "password": lambda v: widget.set_is_password(v),
        "tooltip": lambda v: widget.set_tool_tip_text(v),
        "wrap": lambda v: widget.set_auto_wrap_text(v),
        "font_size": lambda v: widget.set_font_size(float(v)),
        "dim": lambda v: widget.set_opacity(0.7),
        "hidden": lambda v: widget.set_visibility(unreal.SlateVisibility.COLLAPSED),
        "control_font": lambda v: _set_control_font(widget, v),
        "min_height": lambda v: widget.set_min_desired_height(float(v)),
        "min": lambda v: widget.set_min_value(float(v)),
        "max": lambda v: widget.set_max_value(float(v)),
        "slider_min": lambda v: widget.set_min_slider_value(float(v)),
        "slider_max": lambda v: widget.set_max_slider_value(float(v)),
        "delta": lambda v: widget.set_editor_property("delta", float(v)),
    }
    for key, value in props.items():
        try:
            setters[key](value)
        except Exception as exc:
            warnings.append(f"{node['name']}.{key}: {exc}")


def _apply_slot(unreal: Any, slot: Any, node: dict[str, Any], warnings: list[str]) -> None:
    spec = node["slot"]
    if not spec or slot is None:
        return
    try:
        if "pad" in spec:
            left, top, right, bottom = (float(v) for v in spec["pad"])
            slot.set_padding(unreal.Margin(left, top, right, bottom))
        if "fill" in spec:
            slot.set_size(unreal.SlateChildSize(value=float(spec["fill"]), size_rule=unreal.SlateSizeRule.FILL))
        if spec.get("valign") == "center":
            slot.set_vertical_alignment(unreal.VerticalAlignment.V_ALIGN_CENTER)
    except Exception as exc:
        warnings.append(f"{node['name']} slot: {exc}")


def _build_tree(unreal: Any, subsystem: Any, blueprint: Any, node: dict[str, Any], parent: Any,
                warnings: list[str]) -> None:
    info = subsystem.create_and_add_widget(blueprint, getattr(unreal, node["cls"]), node["name"], parent, -1)
    widget = info.get_editor_property("widget")
    if widget is None:
        raise RuntimeError(f"Unreal could not create {node['cls']} '{node['name']}' (see the Output Log).")
    _apply_props(unreal, widget, node, warnings)
    _apply_slot(unreal, info.get_editor_property("slot"), node, warnings)
    for child in node["children"]:
        _build_tree(unreal, subsystem, blueprint, child, widget, warnings)


def ensure_widget_blueprint(*, force: bool = False) -> tuple[Any, dict[str, Any]]:
    """Load the Studio widget asset, building or rebuilding it when missing or out of date."""
    import unreal

    eal = unreal.EditorAssetLibrary
    utility = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
    umg = unreal.get_editor_subsystem(unreal.WidgetBlueprintEditorSubsystem)
    layout = build_layout()
    wanted = layout_hash(layout)
    report: dict[str, Any] = {"asset": EUW_ASSET_PATH, "rebuilt": False, "warnings": []}

    blueprint = eal.load_asset(EUW_ASSET_PATH) if eal.does_asset_exist(EUW_ASSET_PATH) else None
    if blueprint is not None:
        if not isinstance(blueprint, unreal.EditorUtilityWidgetBlueprint):
            raise RuntimeError(f"{EUW_ASSET_PATH} exists but is not an Editor Utility Widget. Rename or remove it.")
        if not force and str(eal.get_metadata_tag(blueprint, LAYOUT_TAG)) == wanted:
            return blueprint, report
        tab_id = utility.get_tab_id_from_blueprint(blueprint)
        if utility.does_tab_exist(tab_id):
            utility.close_tab_by_id(tab_id)
    else:
        blueprint = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            EUW_NAME, EUW_FOLDER, unreal.EditorUtilityWidgetBlueprint, unreal.EditorUtilityWidgetBlueprintFactory())
        if blueprint is None:
            raise RuntimeError(f"Could not create {EUW_ASSET_PATH}.")

    # New assets start with a Canvas Panel root; rebuilds start with our previous tree. Widgets come root first.
    # Cancelling drops these steps from the undo history without reverting them. Otherwise Ctrl+Z in the level
    # would start taking the tab apart.
    transaction = unreal.SystemLibrary.begin_transaction("AI Biome Studio", "Build the Studio tab", blueprint)
    try:
        _rebuild_widgets(unreal, umg, blueprint, layout, report)
    finally:
        unreal.SystemLibrary.cancel_transaction(transaction)
    eal.set_metadata_tag(blueprint, LAYOUT_TAG, wanted)
    if not eal.save_loaded_asset(blueprint, False):
        report["warnings"].append("The widget works but could not be saved (read-only or locked file?).")
    report["rebuilt"] = True
    for warning in report["warnings"]:
        unreal.log_warning(f"[AI Biome Studio] {warning}")
    return blueprint, report


def _rebuild_widgets(unreal: Any, umg: Any, blueprint: Any, layout: dict[str, Any], report: dict[str, Any]) -> None:
    existing = list(umg.get_widgets(blueprint).get_editor_property("widgets"))
    if existing:
        umg.remove_widget(blueprint, existing[0].get_editor_property("widget"))
    existing = None
    _build_tree(unreal, umg, blueprint, layout, None, report["warnings"])
    if not umg.compile_widget_blueprint(blueprint):
        raise RuntimeError(f"{EUW_ASSET_PATH} did not compile (see the Output Log).")
    try:
        unreal.get_default_object(blueprint.generated_class()).set_editor_property("tab_display_name", TAB_TITLE)
    except Exception as exc:
        report["warnings"].append(f"tab title: {exc}")


class StudioUI:
    """Connects the live widget to StudioSession. Looks widgets up by name instead of keeping references."""

    WATCH_SECONDS = 0.5
    LIVE_APPLY_SECONDS = 0.35

    def __init__(self) -> None:
        import unreal

        self.controller = _load_sibling("ue5_studio_controller.py", "aibiome_studio_controller")
        self.session = self.controller.StudioSession()
        self.active_tab = 0
        self.status = "Ready."
        self.results: list[dict[str, Any]] = []
        self.choice: dict[str, Any] | None = None
        self.scan: dict[str, Any] | None = None
        self.synced: dict[str, float] = {}
        self.generating = False
        self._profiling = False
        self.last_timings: dict[str, Any] = {}
        self._search_id = 0
        self._layout_hash = layout_hash(build_layout())
        self._warned_outdated = False
        self._bind_count = 0
        self._keepalive: list[Any] = []
        self._deferred: list[list[Any]] = []
        self._live_at: float | None = None
        self._next_watch = 0.0
        self._closed = False
        self._tick_handle = unreal.register_slate_post_tick_callback(self._tick)

    # -- plumbing --

    def shutdown(self) -> None:
        import unreal

        self._closed = True
        self._keepalive.clear()
        self._deferred.clear()
        if self._tick_handle is not None:
            unreal.unregister_slate_post_tick_callback(self._tick_handle)
            self._tick_handle = None

    def instance(self) -> Any:
        import unreal

        # Polled every WATCH_SECONDS: EditorAssetLibrary would log an error each time during Play In Editor.
        blueprint = unreal.find_object(None, f"{EUW_ASSET_PATH}.{EUW_NAME}")
        if blueprint is None:
            return None
        utility = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
        return utility.find_utility_widget_from_blueprint(blueprint)

    def widget(self, name: str) -> Any:
        root = self.instance()
        return root.find_child_widget_by_name(name) if root else None

    def _tick(self, _delta: float) -> None:
        if self._closed:
            return
        try:
            if self._profiling:
                # Unreal only refreshes its thread and GPU timings on frames that draw a viewport.
                import unreal

                unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_invalidate_viewports()
            due = [job for job in self._deferred if job[0] <= 0]
            self._deferred = [[job[0] - 1, job[1]] for job in self._deferred if job[0] > 0]
            for job in due:
                job[1]()
            now = time.monotonic()
            if self._live_at is not None and now >= self._live_at:
                self._live_at = None
                self._guard(self.on_apply)()
            if now >= self._next_watch:
                self._next_watch = now + self.WATCH_SECONDS
                self.ensure_bound()
        except Exception:
            self._next_watch = time.monotonic() + 5.0
            _log(traceback.format_exc(), error=True)

    def _later(self, action: Callable[[], Any]) -> None:
        """Run after two ticks so the status text is painted before a call that blocks the editor."""
        self._deferred.append([2, self._guard(action)])

    def _guard(self, action: Callable[..., Any]) -> Callable[..., None]:
        def _run(*args: Any) -> None:
            if self._closed:
                return
            try:
                action(*args)
            except Exception as exc:
                _log(traceback.format_exc(), error=True)
                self.say(f"Failed: {exc}")
        return _run

    def say(self, message: str) -> None:
        self.status = str(message)
        _log(self.status)
        widget = self.widget("txt_status")
        if widget:
            widget.set_text(self.status)

    def _set_text(self, name: str, value: str) -> None:
        widget = self.widget(name)
        if widget:
            widget.set_text(value)

    def _show(self, name: str, visible: bool) -> None:
        import unreal

        widget = self.widget(name)
        if widget:
            widget.set_visibility(unreal.SlateVisibility.VISIBLE if visible else unreal.SlateVisibility.COLLAPSED)

    def _fill_combo(self, name: str, options: Any, selected: str | None) -> None:
        combo = self.widget(name)
        combo.clear_options()
        for option in options:
            combo.add_option(option)
        if selected is None:
            combo.clear_selection()
        else:
            combo.set_selected_option(selected)

    def _connect(self, widget: Any, event: str, action: Callable[..., Any]) -> None:
        delegate = getattr(widget, event)
        guarded = self._guard(action)
        # Unreal counts the callable's named parameters and refuses *args, so match each event exactly.
        handlers: dict[str, Callable[..., None]] = {
            "on_clicked": lambda: guarded(),
            "on_value_committed": lambda value, commit_method: guarded(value, commit_method),
            "on_end_slider_movement": lambda value: guarded(value),
        }
        delegate.clear()  # binding the same instance twice would run every click twice
        delegate.add_callable(handlers[event])
        self._keepalive.append(delegate)  # Unreal holds the Python proxy weakly; see the module docstring.

    # -- binding --

    def ensure_bound(self) -> bool:
        """Bind the live widget if it is new. Returns True when a bound widget is on screen."""
        root = self.instance()
        if root is None:
            self._keepalive.clear()
            return False
        marker = root.find_child_widget_by_name("bind_token")
        if marker is None:
            return False
        token = f"{id(self)}:{self._bind_count}"
        if self._keepalive and str(marker.get_text()) == token:
            return True
        if not self._layout_is_current():
            return False
        self._bind_count += 1
        self._bind(root)
        marker.set_text(f"{id(self)}:{self._bind_count}")
        return True

    def _layout_is_current(self) -> bool:
        """After an update the saved widget can predate this code; the Tools menu entry rebuilds it."""
        import unreal

        blueprint = unreal.find_object(None, f"{EUW_ASSET_PATH}.{EUW_NAME}")
        if str(unreal.EditorAssetLibrary.get_metadata_tag(blueprint, LAYOUT_TAG)) == self._layout_hash:
            return True
        if not self._warned_outdated:
            self._warned_outdated = True
            _log("The open Studio tab is from an older version. Reopen it from Tools > AI Biome Composer Studio.")
        return False

    def _bind(self, root: Any) -> None:
        self._keepalive.clear()
        find = root.find_child_widget_by_name
        defaults = self.controller.default_studio_state()

        self._fill_combo("cmb_preset", PRESETS, defaults["preset"])
        self._fill_combo("cmb_resolution", RESOLUTIONS, str(defaults["resolution"]))
        self._fill_combo("cmb_tier", TIERS, defaults["tier"])
        self._fill_combo("cmb_fab_mode", [label for label, _ in FAB_MODES], FAB_MODES[0][0])
        has_env_key = bool(os.environ.get(API_KEY_ENV, "").strip())
        self._set_text("txt_api_note", f"Using {API_KEY_ENV} unless you type a key here. Keys are never saved."
                       if has_env_key else f"Needed for prompts only. {API_KEY_ENV} is not set. Keys are never saved.")

        for name, method in BUTTON_HANDLERS.items():
            self._connect(find(name), "on_clicked", getattr(self, method))
        for index, (key, _) in enumerate(TABS):
            self._connect(find(f"btn_tab_{key}"), "on_clicked", lambda i=index: self.show_tab(i))
        for index in range(FAB_ROW_COUNT):
            self._connect(find(f"btn_fab_open_{index}"), "on_clicked", lambda i=index: self.on_open_listing(i))
            self._connect(find(f"btn_fab_install_{index}"), "on_clicked", lambda i=index: self.on_install(i))
        for key, *_ in SLIDERS:
            spin = find(slider_widget_name(key))
            spin.set_value(float(defaults[key]))
            if key not in SCATTER_ONLY_KEYS:
                self._connect(spin, "on_value_committed", self.on_slider_released)
                self._connect(spin, "on_end_slider_movement", self.on_slider_released)

        self.show_tab(self.active_tab)
        self._render_results()
        self._render_choice()
        find("btn_generate").set_is_enabled(not self.generating)
        self.scan = None
        self._live_at = None
        self._later(self.on_scan)

    def show_tab(self, index: int) -> None:
        import unreal

        self.active_tab = index
        self.widget("tabs").set_active_widget_index(index)
        for i, (key, _) in enumerate(TABS):
            shade = 1.0 if i == index else 0.45
            self.widget(f"btn_tab_{key}").set_background_color(unreal.LinearColor(shade, shade, shade, 1.0))

    # -- generate --

    def on_generate(self) -> None:
        if self.generating:
            self.say("A biome is already being generated.")
            return
        prompt = str(self.widget("txt_prompt").get_text()).strip()
        key = str(self.widget("txt_api_key").get_text()).strip() or os.environ.get(API_KEY_ENV, "").strip()
        if prompt and not key:
            self.say(f"A prompt needs an API key. Enter one, set {API_KEY_ENV}, or clear the prompt to use a preset.")
            return
        preset = str(self.widget("cmb_preset").get_selected_option())
        self._set_generating(True)
        self.say(f"Generating {'from your prompt' if prompt else preset}. You can keep working.")
        try:
            self.session.generate_pack_async(
                prompt=prompt, preset=preset, api_key=key,
                resolution=int(self.widget("cmb_resolution").get_selected_option()),
                tier=str(self.widget("cmb_tier").get_selected_option()),
                on_done=self._guard(self._generated))
        except Exception:
            self._set_generating(False)
            raise

    def _set_generating(self, busy: bool) -> None:
        self.generating = busy
        button = self.widget("btn_generate")
        if button:
            button.set_is_enabled(not busy)

    def _generated(self, pack_dir: str, error: str) -> None:
        if error:
            self._set_generating(False)
            _log(error, error=True)
            self.say(f"Generation failed: {error.strip().splitlines()[-1][:300]}")
            return
        self.say("Importing into the open level. The editor will pause.")
        self._later(lambda: self._import_pack(pack_dir))

    def _import_pack(self, pack_dir: str) -> None:
        try:
            importer = _load_sibling("ue5_import.py", "aibiome_studio_import")
            report = importer.run(pack_dir)
            self._scan(importer.slugify(report["biome"]))
            self.say(f"Imported {report['biome']}. Use Re-Scatter PCG to add foliage.")
        finally:
            self._set_generating(False)

    # -- Fab --

    def on_search(self) -> None:
        query = str(self.widget("txt_search").get_text()).strip()
        mode = fab_mode_key(self.widget("cmb_fab_mode").get_selected_option())
        if not query and mode != "my_library":
            self.say("Enter something to search for.")
            return
        self._search_id += 1
        search_id = self._search_id
        self.say("Searching Fab...")

        def _done(items: list[dict[str, Any]], error: str) -> None:
            if search_id != self._search_id:
                return
            self.results = [] if error else items[:FAB_ROW_COUNT]
            self.choice = None
            self._render_results()
            self._render_choice()
            self.say(f"Fab search failed: {error}" if error else
                     f"{len(self.results)} results." if self.results else "No results. Try different keywords.")

        self.session.search_fab(query, mode, self._guard(_done))

    def _render_results(self) -> None:
        for index in range(FAB_ROW_COUNT):
            item = self.results[index] if index < len(self.results) else None
            self._show(f"fab_row_{index}", item is not None)
            if item is None:
                continue
            title, detail, installable = describe_listing(item)
            self._set_text(f"fab_title_{index}", title)
            self._set_text(f"fab_seller_{index}", detail)
            self.widget(f"btn_fab_install_{index}").set_is_enabled(installable)
            self.widget(f"btn_fab_open_{index}").set_is_enabled(is_fab_url(item.get("fabUrl", "")))

    def on_open_listing(self, index: int) -> None:
        import unreal

        url = self.results[index]["fabUrl"]
        if is_fab_url(url):
            unreal.SystemLibrary.launch_url(url)

    def on_install(self, index: int) -> None:
        listing = self.results[index]
        formats = format_choice(listing)
        if formats:
            self.choice = {"listing": listing, "options": formats, "labels": [f["assetFormat"] for f in formats],
                           "kind": "format", "message": f"{listing['title']} comes in two formats. Choose one."}
            self._render_choice()
            self.say(self.choice["message"])
            return
        self._install(listing)

    def _install(self, listing: dict[str, Any], file_id: str = "") -> None:
        title = listing.get("title") or "this listing"
        self.choice = None
        self._render_choice()
        self.say(f"Asking Fab for {title}...")

        def _done(response: dict[str, Any], error: str) -> None:
            if error:
                self.say(f"Install failed: {error}")
                return
            message, files = interpret_install(response, title)
            if files:
                self.choice = {"listing": listing, "options": files, "labels": [f["fileName"] for f in files],
                               "kind": "file", "message": message}
                self._render_choice()
            self.say(message)

        self.session.install_fab(listing, self._guard(_done), file_id=file_id)

    def _render_choice(self) -> None:
        self._show("box_choice", self.choice is not None)
        if self.choice:
            self._set_text("txt_choice", self.choice["message"])
            self._fill_combo("cmb_choice", [f"{i + 1}. {name}" for i, name in enumerate(self.choice["labels"])], None)

    def on_choice_install(self) -> None:
        if not self.choice:
            return
        index = int(self.widget("cmb_choice").get_selected_index())
        if not 0 <= index < len(self.choice["options"]):
            self.say("Choose an entry from the list first.")
            return
        listing, option = self.choice["listing"], self.choice["options"][index]
        if self.choice["kind"] == "file":
            self._install(listing, file_id=option["fileId"])
        else:
            self._install({**listing, "installOptions": [option]})

    def on_choice_cancel(self) -> None:
        self.choice = None
        self._render_choice()
        self.say("Install cancelled.")

    # -- scatter and lookdev --

    def _scan(self, slug: str | None = None) -> dict[str, Any]:
        previous = self.session.slug
        self.session.slug = None
        try:
            result = self.session.scan_level(slug)
        except Exception:
            # With several biomes in the level, stay on the one we were working on.
            if slug or not previous:
                raise
            result = self.session.scan_level(previous)
        for key, *_ in SLIDERS:
            spin = self.widget(slider_widget_name(key))
            if spin and key not in SCATTER_ONLY_KEYS:  # density is not stored in the level
                spin.set_value(float(result["state"][key]))
                self.synced[key] = float(spin.get_value())
        self.scan = result
        self._live_at = None
        self._set_text("txt_scan", f"{result['landscape']}: {result['total_instances']:,} instances "
                                   f"of {result['pcg_mesh_count']} meshes")
        return result

    def on_scan(self) -> None:
        try:
            result = self._scan()
        except Exception as exc:
            self.scan = None
            if type(exc).__name__ != "WirerError":
                raise
            if "Several" in str(exc):
                note = "This level has several biomes. Keep one to edit it here."
            else:
                note = "No biome in this level yet. Generate one, or open a level that has one."
            self._set_text("txt_scan", note)
            self.say(note)
            return
        self.say(f"Scanned {result['slug']}.")

    def slider_values(self) -> dict[str, float]:
        return {key: float(self.widget(slider_widget_name(key)).get_value()) for key, *_ in SLIDERS}

    def _current_state(self) -> dict[str, Any] | None:
        if self.scan is None:
            self.say("Scan the level first, so the sliders start from its current look.")
            return None
        return merge_state(self.session.scan_level()["state"], changed_sliders(self.slider_values(), self.synced))

    def on_slider_released(self, *_: Any) -> None:
        if self.scan is not None and self.widget("chk_live").is_checked():
            self._live_at = time.monotonic() + self.LIVE_APPLY_SECONDS

    def on_apply(self) -> None:
        state = self._current_state()
        if state is not None:
            self._live_at = None
            result = self.session.apply_lookdev(state)
            self._scan(result["slug"])
            self.say(f"Lookdev applied to {result['slug']}. Ctrl+Z undoes it.")

    def on_discover(self) -> None:
        self._start_scatter("Scattering every matching project asset.", self.session.auto_discover_and_scatter)

    def on_rescatter(self) -> None:
        self._start_scatter("Re-scattering the current meshes.", self.session.rescatter)

    def _start_scatter(self, message: str, build: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        if self.scan is None:
            self.say("Scan the level first. Scattering needs an AI Biome landscape.")
            return
        self.say(f"{message} The editor will pause.")
        self._later(lambda: self._scatter(build))

    def _scatter(self, build: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        state = self._current_state()
        if state is None:
            return
        result = build(state)
        counts = ", ".join(f"{slot.replace('Meshes', '').lower()} {n}" for slot, n in result["slot_counts"].items())
        self.say(f"Scatter rebuilt for {result['slug']}. Meshes used: {counts}.")

    def on_profile(self) -> None:
        if self._profiling:
            return
        self._profiling = True
        self.last_timings = {}
        samples: list[dict[str, Any]] = []
        self.say("Measuring...")

        def _sample() -> None:
            self.session.profile_frame(self._guard(_done))

        def _done(timings: dict[str, Any], error: str) -> None:
            if error:
                self._profiling = False
                self.say(f"Could not read frame timings: {error}")
                return
            samples.append(timings)
            if len(samples) < PROFILE_WARMUP + PROFILE_SAMPLES:
                self._later(_sample)
                return
            self._profiling = False
            self.last_timings = median_timings(samples[PROFILE_WARMUP:])
            self._set_text("txt_profile", format_timings(self.last_timings))
            self.say("Frame timings updated.")

        try:
            _sample()
        except Exception:
            self._profiling = False
            raise


def _runtime() -> Any:
    return sys.modules.setdefault(RUNTIME_NAME, types.ModuleType(RUNTIME_NAME))


def register_menu() -> None:
    """Add Tools > AI Biome Composer Studio (safe to call again)."""
    import unreal

    menus = unreal.ToolMenus.get()
    menu = menus.extend_menu(MENU_NAME)
    menus.remove_entry(MENU_NAME, MENU_SECTION, MENU_ENTRY)
    menu.add_section(MENU_SECTION, "AI Biome Composer")
    entry = unreal.ToolMenuEntry(name=MENU_ENTRY, type=unreal.MultiBlockType.MENU_ENTRY)
    entry.set_label(TAB_TITLE)
    entry.set_tool_tip("Generate biomes, install Fab assets, and tune scatter and lighting.")
    entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "",
                             bootstrap_code(str(Path(__file__).resolve()), "open_studio()"))
    menu.add_menu_entry(MENU_SECTION, entry)
    menus.refresh_all_widgets()


def startup() -> None:
    """Editor start: add the menu entry, and serve a Studio tab that Unreal restores from the saved layout."""
    register_menu()
    runtime = _runtime()
    if getattr(runtime, "ui", None) is None:
        runtime.ui = StudioUI()


def open_studio(*, rebuild: bool = False) -> dict[str, Any]:
    """Build the asset if needed, register the menu entry, then spawn and bind the docked tab."""
    import unreal

    runtime = _runtime()
    previous = getattr(runtime, "ui", None)
    if previous is not None and previous.generating:
        # Replacing the session now would drop the running job's import step.
        ui = previous
        blueprint = unreal.EditorAssetLibrary.load_asset(EUW_ASSET_PATH)
        report: dict[str, Any] = {"asset": EUW_ASSET_PATH, "rebuilt": False, "warnings": []}
    else:
        if previous is not None:
            previous.shutdown()
            runtime.ui = None
        blueprint, report = ensure_widget_blueprint(force=rebuild)
        ui = runtime.ui = StudioUI()
    register_menu()
    utility = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
    utility.spawn_and_register_tab(blueprint)
    report["bound"] = ui.ensure_bound()
    return report


def install_startup() -> str:
    """Register the menu entry on every editor start through <Project>/Content/Python/init_unreal.py."""
    import unreal

    folder = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir())) / "Python"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "init_unreal.py"
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    target.write_text(merge_startup_script(existing, str(Path(__file__).resolve())), encoding="utf-8")
    _log(f"Menu entry will load on start from {target}")
    return str(target)


class StudioVerifier:
    """Presses the real buttons and records what happened. Never installs anything from Fab."""

    TIMEOUT_SECONDS = 90.0

    def __init__(self, open_report: dict[str, Any], *, scatter: bool = False) -> None:
        import unreal

        self.ui = _runtime().ui
        self.folder = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "AIBiome"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.report: dict[str, Any] = {"finished": False, "open": open_report, "steps": {}}
        self.steps: list[tuple[str, Callable[[], Any], Callable[[], Any]]] = [
            ("widgets", lambda: None, self._check_widgets),
            ("tools_menu_found", lambda: None, lambda: bool(unreal.ToolMenus.get().find_menu(MENU_NAME))),
            ("preview", lambda: None, self._export_preview),
            ("garbage_collection", self._collect_garbage, lambda: True),
            ("scan", lambda: self._press("btn_scan"), lambda: self.ui.scan),
            ("profile", lambda: self._press("btn_profile"), lambda: self.ui.last_timings),
            ("search", self._search, self._search_result),
            ("apply_unchanged", lambda: self._press("btn_apply"), lambda: self._said("Lookdev applied")),
        ]
        if scatter:
            self.steps.append(("scatter", lambda: self._press("btn_scatter"), lambda: self._said("Scatter rebuilt")))
        self.index = -1
        self.deadline = 0.0
        self.wait_ticks = 30
        self._write()
        self.handle = unreal.register_slate_post_tick_callback(self._tick)

    def _collect_garbage(self) -> None:
        import unreal

        unreal.SystemLibrary.collect_garbage()  # runs at the end of the frame
        self.wait_ticks = 10

    def _press(self, name: str) -> None:
        if name == "btn_scan":
            self.ui.scan = None
        self.ui.status = ""
        self.ui.widget(name).on_clicked.broadcast()

    def _said(self, prefix: str) -> str | None:
        return self.ui.status if self.ui.status.startswith(prefix) else None

    def _search(self) -> None:
        self.ui.widget("txt_search").set_text("fern")
        self._press("btn_search")

    def _search_result(self) -> Any:
        return [{"title": r["title"], "fabUrl": r["fabUrl"]} for r in self.ui.results] or self._said("No results")

    def _check_widgets(self) -> int:
        names = [node["name"] for node in iter_layout(build_layout())]
        missing = [name for name in names if self.ui.widget(name) is None]
        if missing:
            raise RuntimeError(f"Missing widgets: {missing}")
        return len(names)

    def _export_preview(self) -> str:
        import unreal

        target = str(self.folder / "studio_preview.png")
        umg = unreal.get_editor_subsystem(unreal.WidgetBlueprintEditorSubsystem)
        if not umg.export_widget_preview_to_png(unreal.EditorAssetLibrary.load_asset(EUW_ASSET_PATH), target):
            raise RuntimeError("Unreal did not write the preview image.")
        return target

    def _write(self) -> None:
        target = self.folder / "studio_verify.json"
        target.write_text(json.dumps(self.report, indent=2, default=str), encoding="utf-8")

    def _record(self, ok: bool, detail: Any) -> None:
        self.report["steps"][self.steps[self.index][0]] = {"ok": ok, "detail": detail}
        self._write()
        self._next()

    def _next(self) -> None:
        import unreal

        self.index += 1
        self.deadline = time.monotonic() + self.TIMEOUT_SECONDS
        if self.index >= len(self.steps):
            unreal.unregister_slate_post_tick_callback(self.handle)
            failed = [name for name, step in self.report["steps"].items() if not step["ok"]]
            self.report.update(finished=True, failed=failed)
            self._write()
            self.ui.say(f"Self-test finished. {'Failed: ' + ', '.join(failed) if failed else 'All steps passed.'}")
            return
        try:
            self.steps[self.index][1]()
        except Exception as exc:
            self._record(False, str(exc))

    def _tick(self, _delta: float) -> None:
        if self.wait_ticks > 0:
            self.wait_ticks -= 1
            return
        if self.index < 0:
            self._next()
            return
        if self.index >= len(self.steps):
            return
        try:
            detail = self.steps[self.index][2]()
        except Exception as exc:
            self._record(False, str(exc))
            return
        if detail:
            self._record(True, detail)
        elif time.monotonic() > self.deadline or self.ui.status.startswith(
                ("Failed", "Fab search failed", "No biome", "This level has several", "Scan the level", "Could not read")):
            self._record(False, self.ui.status or "Timed out.")


def verify(*, scatter: bool = False, rebuild: bool = False) -> None:
    report = open_studio(rebuild=rebuild)
    _runtime().verifier = StudioVerifier(report, scatter=scatter)


def main(argv: list[str] | None = None) -> None:
    args = set(sys.argv[1:] if argv is None else argv)
    # `py file.py` runs in a throwaway namespace, so hand over to a module that outlives this call.
    module = _load_sibling(Path(__file__).name, MODULE_NAME)
    if "--install-startup" in args:
        module.install_startup()
    if "--verify" in args:
        module.verify(scatter="--scatter" in args, rebuild="--rebuild" in args)
    else:
        module.open_studio(rebuild="--rebuild" in args)


if __name__ == "__main__":
    main()
