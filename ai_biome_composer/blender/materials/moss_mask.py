"""Shared directional shaded-moss mask for terrain & prop shaders (surface_story.moisture_bias + key-sun direction)."""

from __future__ import annotations

from typing import Any, Iterable

import bpy

from ...core.spec_validator import compute_moss_shade_direction
from ..node_graph import get_socket

# Every DOT_PRODUCT node carrying the horizontal "away from the sun" vector is named with this prefix so a later
# Relight / camera-relative sun alignment can re-aim moss without rebuilding the material.
MOSS_SHADE_NODE_PREFIX = "AI_Moss_ShadeDot"


def build_directional_moss_mask(
    nodes: Any,
    links: Any,
    normal_sock: Any,
    *,
    shade_dir: tuple[float, float, float],
    moisture_bias: float,
    up_range: tuple[float, float] = (0.55, 0.92),
    with_crevice: bool = True,
    crevice_distance: float = 0.35,
    x: float = -900.0,
    y: float = 1100.0,
) -> dict[str, Any]:
    """Build a moss coverage mask that favours upward caps and faces turned away from the key sun.

    - up = smoothstep(up_range, N.z)                         : moss settles on caps & ledges
    - shade = smoothstep(-0.5, 0.6, dot(N, shade_dir))       : faces looking away from the sun stay damp
    - gate = mix(1, shade, 0.85)                             : sunlit faces keep only 15% of their cap moss
    - side creep = shade * 0.55 * moisture_bias              : humid biomes creep moss down shaded walls
    - crevice (optional AO) concentrates moss in cracks and reports a darkening factor.

    Returns {"mask", "gate", "crevice"} sockets ("crevice" is None when with_crevice is False).
    """
    mb = max(0.0, min(1.0, float(moisture_bias)))

    sep = nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (x, y)
    links.new(normal_sock, sep.inputs["Vector"])

    up = nodes.new("ShaderNodeMapRange")
    up.location = (x + 180, y + 120)
    up.clamp = True
    up.interpolation_type = "SMOOTHSTEP"
    up.inputs["From Min"].default_value = float(up_range[0])
    up.inputs["From Max"].default_value = float(up_range[1])
    links.new(sep.outputs["Z"], up.inputs["Value"])

    shade_dot = nodes.new("ShaderNodeVectorMath")
    shade_dot.operation = "DOT_PRODUCT"
    shade_dot.name = MOSS_SHADE_NODE_PREFIX
    shade_dot.label = "Moss Shade Direction"
    shade_dot.location = (x + 180, y - 60)
    links.new(normal_sock, shade_dot.inputs[0])
    shade_dot.inputs[1].default_value = tuple(float(c) for c in shade_dir)

    shade = nodes.new("ShaderNodeMapRange")
    shade.location = (x + 360, y - 60)
    shade.clamp = True
    shade.interpolation_type = "SMOOTHSTEP"
    shade.inputs["From Min"].default_value = -0.5
    shade.inputs["From Max"].default_value = 0.6
    links.new(shade_dot.outputs["Value"], shade.inputs["Value"])

    gate = nodes.new("ShaderNodeMath")
    gate.operation = "MULTIPLY_ADD"
    gate.use_clamp = True
    gate.location = (x + 540, y - 60)
    links.new(shade.outputs["Result"], gate.inputs[0])
    gate.inputs[1].default_value = 0.85
    gate.inputs[2].default_value = 0.15

    up_g = nodes.new("ShaderNodeMath")
    up_g.operation = "MULTIPLY"
    up_g.use_clamp = True
    up_g.location = (x + 720, y + 60)
    links.new(up.outputs["Result"], up_g.inputs[0])
    links.new(gate.outputs["Value"], up_g.inputs[1])

    side = nodes.new("ShaderNodeMath")
    side.operation = "MULTIPLY"
    side.use_clamp = True
    side.location = (x + 720, y - 120)
    links.new(shade.outputs["Result"], side.inputs[0])
    side.inputs[1].default_value = 0.55 * mb

    raw = nodes.new("ShaderNodeMath")
    raw.operation = "MAXIMUM"
    raw.use_clamp = True
    raw.location = (x + 900, y)
    links.new(up_g.outputs["Value"], raw.inputs[0])
    links.new(side.outputs["Value"], raw.inputs[1])

    strength = nodes.new("ShaderNodeMath")
    strength.operation = "MULTIPLY"
    strength.use_clamp = True
    strength.location = (x + 1080, y)
    links.new(raw.outputs["Value"], strength.inputs[0])
    strength.inputs[1].default_value = 0.35 + 0.9 * mb
    mask_sock = strength.outputs["Value"]

    crevice_sock = None
    if with_crevice:
        ao = nodes.new("ShaderNodeAmbientOcclusion")
        ao.location = (x + 720, y - 320)
        ao.samples = 8
        ao.only_local = True
        ao.inputs["Distance"].default_value = float(crevice_distance)

        cav = nodes.new("ShaderNodeMapRange")
        cav.location = (x + 900, y - 320)
        cav.clamp = True
        cav.inputs["From Min"].default_value = 0.55
        cav.inputs["From Max"].default_value = 0.95
        cav.inputs["To Min"].default_value = 1.0
        cav.inputs["To Max"].default_value = 0.0
        links.new(ao.outputs["AO"], cav.inputs["Value"])
        crevice_sock = cav.outputs["Result"]

        # Tighter moss: thinner on open faces (x0.70), fuller packed into cracks (up to x1.30)
        boost = nodes.new("ShaderNodeMath")
        boost.operation = "MULTIPLY_ADD"
        boost.location = (x + 1080, y - 320)
        links.new(crevice_sock, boost.inputs[0])
        boost.inputs[1].default_value = 0.60
        boost.inputs[2].default_value = 0.70

        tight = nodes.new("ShaderNodeMath")
        tight.operation = "MULTIPLY"
        tight.use_clamp = True
        tight.location = (x + 1260, y - 120)
        links.new(mask_sock, tight.inputs[0])
        links.new(boost.outputs["Value"], tight.inputs[1])
        mask_sock = tight.outputs["Value"]

    return {"mask": mask_sock, "gate": gate.outputs["Value"], "crevice": crevice_sock}


def build_crevice_darkened_moss_color(
    nodes: Any,
    links: Any,
    moss_color: tuple[float, float, float],
    crevice_sock: Any | None,
    *,
    x: float = -200.0,
    y: float = 1100.0,
) -> Any | None:
    """Return an RGBA socket blending moss toward a deeper damp tone inside crevices (None without a crevice mask)."""
    if crevice_sock is None:
        return None
    deep = tuple(max(0.008, c * 0.52) for c in moss_color)
    mix = nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.location = (x, y)
    links.new(crevice_sock, get_socket(mix.inputs, "Factor", socket_type="VALUE"))
    get_socket(mix.inputs, "A", socket_type="RGBA").default_value = (float(moss_color[0]), float(moss_color[1]), float(moss_color[2]), 1.0)
    get_socket(mix.inputs, "B", socket_type="RGBA").default_value = (deep[0], deep[1], deep[2], 1.0)
    return get_socket(mix.outputs, "Result", socket_type="RGBA")


def update_moss_shade_direction(
    sun_elevation_deg: float,
    sun_rotation_deg: float,
    materials: Iterable[bpy.types.Material] | None = None,
) -> int:
    """Re-aim every directional moss mask at the current key sun. Returns the number of nodes updated."""
    shade_dir = compute_moss_shade_direction(sun_elevation_deg, sun_rotation_deg)
    mats = list(materials) if materials is not None else list(bpy.data.materials)
    updated = 0
    for mat in mats:
        tree = getattr(mat, "node_tree", None)
        if tree is None:
            continue
        for node in tree.nodes:
            if node.bl_idname == "ShaderNodeVectorMath" and node.name.startswith(MOSS_SHADE_NODE_PREFIX):
                node.inputs[1].default_value = shade_dir
                updated += 1
    return updated
