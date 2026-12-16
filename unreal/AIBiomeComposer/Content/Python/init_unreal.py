"""Runs when Unreal Editor starts: adds the Tools menu entry and reconnects a Studio tab left open last time."""

import importlib.util
import sys
import traceback
from pathlib import Path

import unreal


def _start() -> None:
    path = Path(__file__).resolve().parent / "ai_biome_composer" / "export" / "ue5_studio_ui.py"
    spec = importlib.util.spec_from_file_location("aibiome_studio_ui", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["aibiome_studio_ui"] = module
    spec.loader.exec_module(module)
    module.startup()


if not unreal.SystemLibrary.is_unattended():
    try:
        _start()
    except Exception:
        unreal.log_error("[AI Biome Studio] Could not start:\n" + traceback.format_exc())
