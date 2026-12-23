"""Live Walk vs Cinematic rendering quality profiles for AI Biome Composer (UE 5.9).

Everything above the "Unreal side" banner is pure Python (unit-tested without Unreal).
- Live Walk trims Lumen downsampling, screen percentage, and runtime PCG radius for smooth interactive framerate.
- Cinematic locks maximum Nanite/Lumen/Foliage fidelity and wide runtime PCG streaming for MRQ renders.
"""

from __future__ import annotations

from typing import Any

MODES = ("Live Walk", "Cinematic")

LIVE_WALK_CVARS: dict[str, float] = {
    "sg.GlobalIlluminationQuality": 1.0,
    "sg.ShadowQuality": 2.0,
    "sg.ReflectionQuality": 1.0,
    "r.Lumen.DiffuseIndirect.Allow": 0.0,
    "r.Lumen.Reflections.Allow": 0.0,
    "r.ScreenPercentage": 67.0,
    "r.RayTracing.Culling.Radius": 25000.0,
    "foliage.CullDistanceScale": 0.60,
    "foliage.LODDistanceScale": 0.75,
    "r.Nanite.MaxPixelsPerEdge": 1.0,
    "r.Nanite.ViewMeshLODBias.Offset": 0.0,
}

CINEMATIC_CVARS: dict[str, float] = {
    "sg.GlobalIlluminationQuality": 3.0,
    "sg.ShadowQuality": 3.0,
    "sg.ReflectionQuality": 3.0,
    "r.Lumen.DiffuseIndirect.Allow": 1.0,
    "r.Lumen.Reflections.Allow": 1.0,
    "r.ScreenPercentage": 100.0,
    "r.Lumen.ScreenProbeGather.DownsampleFactor": 16.0,
    "r.RayTracing.Nanite.Mode": 1.0,
    "r.RayTracing.Culling.Radius": 150000.0,
    "r.Nanite.MaxPixelsPerEdge": 0.25,
    "r.Nanite.ViewMeshLODBias.Offset": -1.0,
    "foliage.CullDistanceScale": 3.0,
    "foliage.LODDistanceScale": 3.0,
    "foliage.MinimumScreenSize": 0.00001,
}

PCG_RADII_CM: dict[str, float] = {
    "Live Walk": 14000.0,
    "Cinematic": 26000.0,
}


def normalize_mode(mode: str | None) -> str:
    text = (mode or "").strip()
    if text in MODES:
        return text
    return "Cinematic" if text.lower() == "cinematic" else "Live Walk"


def cvar_map(mode: str, overrides: dict[str, float] | None = None) -> dict[str, float]:
    """Return console variables for ``mode`` ('Live Walk' or 'Cinematic') with optional overrides."""
    base = dict(CINEMATIC_CVARS if normalize_mode(mode) == "Cinematic" else LIVE_WALK_CVARS)
    if overrides:
        base.update({k: float(v) for k, v in overrides.items()})
    return base


def pcg_radius_cm(mode: str) -> float:
    return PCG_RADII_CM[normalize_mode(mode)]


# ----------------------------------------------------------------------------
# Unreal side
# ----------------------------------------------------------------------------


def set_valley_pcg_radius(unreal: Any, slug: str | None, radius_cm: float) -> bool:
    """Update generation_radii on AI_Biome_<slug>_PCG_ValleyDetail if present in the open level."""
    if not slug:
        return False
    label = f"AI_Biome_{slug}_PCG_ValleyDetail"
    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actor = next((a for a in eas.get_all_level_actors() if a.get_actor_label() == label), None)
    if actor is None:
        return False
    comp = actor.get_component_by_class(unreal.PCGComponent)
    if comp is None:
        return False
    comp.set_editor_property("override_generation_radii", True)
    radii = comp.get_editor_property("generation_radii")
    for prop in ("radius6400", "radius12800", "radius25600", "radius_unbounded"):
        try:
            pq = radii.get_editor_property(prop)
            pq.set_editor_property("default", float(radius_cm))
            radii.set_editor_property(prop, pq)
        except Exception:
            pass
    try:
        pq = radii.get_editor_property("cleanup_radius_scalar")
        pq.set_editor_property("default", 1.25)
        radii.set_editor_property("cleanup_radius_scalar", pq)
    except Exception:
        pass
    comp.set_editor_property("generation_radii", radii)
    try:
        comp.refresh_pcg_runtime_component(False)
    except Exception:
        pass
    return True


def apply_quality_mode(unreal: Any, mode: str, slug: str | None = None, world: Any = None,
                       *, managed_cvars=()) -> dict[str, Any]:
    """Apply Live Walk or Cinematic CVars and runtime PCG streaming radius to ``world`` (or active editor world)."""
    chosen = normalize_mode(mode)
    if world is None:
        world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    # MRQ owns explicitly overridden variables, including restoration after PIE.
    cvars = {k: v for k, v in cvar_map(chosen).items() if k not in managed_cvars}
    if world is not None:
        for name, val in cvars.items():
            num = int(val) if float(val).is_integer() and name in (
                "sg.GlobalIlluminationQuality",
                "sg.ShadowQuality",
                "sg.ReflectionQuality",
                "r.Lumen.DiffuseIndirect.Allow",
                "r.Lumen.ScreenProbeGather.DownsampleFactor",
                "r.Lumen.Reflections.Allow",
                "r.Shadow.Virtual.Enable",
                "r.RayTracing.Nanite.Mode",
            ) else val
            try:
                unreal.SystemLibrary.execute_console_command(world, f"{name} {num}")
            except Exception:
                pass
    radius = pcg_radius_cm(chosen)
    pcg_updated = set_valley_pcg_radius(unreal, slug, radius)
    return {"mode": chosen, "cvars": len(cvars), "pcg_radius_cm": radius, "pcg_updated": pcg_updated}
