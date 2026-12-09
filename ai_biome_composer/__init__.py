"""AI Biome Composer — Blender 5.0 Extension entry point."""

from __future__ import annotations

import bpy

from .operators import OPERATOR_CLASSES
from .ui import AIBiomeSceneProperties, UI_CLASSES

CLASSES = (*UI_CLASSES, *OPERATOR_CLASSES)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.ai_biome = bpy.props.PointerProperty(type=AIBiomeSceneProperties)


def unregister() -> None:
    if hasattr(bpy.types.Scene, "ai_biome"):
        del bpy.types.Scene.ai_biome
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
