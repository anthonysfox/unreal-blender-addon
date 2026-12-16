"""Procedural meshes, Poly Haven 3D scan importer, hybrid GN tree skinner, and 4-tier ecosystem scatter."""

from __future__ import annotations

from .ecosystem_gn import (
    attach_horizon_midring_scatter,
    attach_prop_layers,
    build_prop_collection,
    create_ecosystem_node_group,
)
from .rock_builder import (
    build_geology_boulder_mesh,
    build_geology_cliff_slab_mesh,
    build_geology_spire_mesh,
)
from .tree_skin_gn import build_hybrid_tree_prototype, create_tree_skin_node_group

__all__ = [
    "attach_horizon_midring_scatter",
    "attach_prop_layers",
    "build_geology_boulder_mesh",
    "build_geology_cliff_slab_mesh",
    "build_geology_spire_mesh",
    "build_hybrid_tree_prototype",
    "build_prop_collection",
    "create_ecosystem_node_group",
    "create_tree_skin_node_group",
]
