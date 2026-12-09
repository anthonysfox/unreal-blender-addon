"""Blender 5.0 safe node-graph, socket, material, and collection utilities."""

from __future__ import annotations

from typing import Any

import bpy


def ensure_node_tree(datablock: Any):
    """Return an active Material or World node tree safely across Blender 4.x and 5.0."""
    tree = getattr(datablock, "node_tree", None)
    if tree is None or (hasattr(datablock, "use_nodes") and not datablock.use_nodes):
        try:
            datablock.use_nodes = True
        except Exception:
            pass
        tree = getattr(datablock, "node_tree", None)
    return tree


def find_node_by_type(nodes: Any, node_type: str):
    """Find a node safely by its type enum (locale-independent)."""
    for node in nodes:
        if node.type == node_type:
            return node
    return None


def get_socket(sockets: Any, *candidate_names: str, socket_type: str | None = None):
    """Locate a node socket by candidate name(s) and optional socket type (e.g. 'RGBA', 'VALUE', 'VECTOR')."""
    for name in candidate_names:
        for sock in sockets:
            if sock.name == name:
                if socket_type is None or sock.type == socket_type:
                    if getattr(sock, "enabled", True):
                        return sock
        # Second pass ignoring enabled flag in case node mode hasn't refreshed yet.
        for sock in sockets:
            if sock.name == name:
                if socket_type is None or sock.type == socket_type:
                    return sock
    # Fallback by socket type only if a single name wasn't matched.
    if socket_type is not None:
        for sock in sockets:
            if sock.type == socket_type and getattr(sock, "enabled", True):
                return sock
    raise KeyError(f"Could not find socket {candidate_names!r} (type={socket_type}) on {sockets!r}")


def set_enum_safe(obj: Any, prop_name: str, preferred_values: tuple[str, ...]) -> str | None:
    """Set an enum property to the first supported value in preferred_values."""
    rna_prop = obj.bl_rna.properties.get(prop_name)
    if rna_prop is None:
        return None
    valid = {item.identifier for item in rna_prop.enum_items}
    for val in preferred_values:
        if val in valid:
            setattr(obj, prop_name, val)
            return val
    return None


def add_interface_socket(
    node_group: Any,
    name: str,
    in_out: str,
    socket_type: str,
    default_value: Any = None,
    min_value: Any = None,
    max_value: Any = None,
    subtype: str | None = None,
):
    """Create a Geometry/Shader Node Group interface socket using Blender 4.0+/5.0 API."""
    sock = node_group.interface.new_socket(
        name=name,
        in_out=in_out,
        socket_type=socket_type,
    )
    if subtype and hasattr(sock, "subtype"):
        try:
            sock.subtype = subtype
        except Exception:
            pass
    if min_value is not None and hasattr(sock, "min_value"):
        sock.min_value = min_value
    if max_value is not None and hasattr(sock, "max_value"):
        sock.max_value = max_value
    if default_value is not None and hasattr(sock, "default_value"):
        sock.default_value = default_value
    return sock


def _find_modifier_socket_identifier(modifier: Any, socket_name: str) -> str | None:
    node_group = getattr(modifier, "node_group", None)
    if node_group is None:
        return None
    for item in node_group.interface.items_tree:
        if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == socket_name:
            return item.identifier
    return None


def get_modifier_input(modifier: Any, socket_name: str, default: Any = None) -> Any:
    """Read a Geometry Nodes modifier input cleanly across Blender 5.0–5.3+ (RNA properties first)."""
    identifier = _find_modifier_socket_identifier(modifier, socket_name)
    if not identifier:
        return default

    # Blender 5.2+/5.3 RNA properties path (avoids TypeError from direct IDProperty modifier["Socket_X"] indexing)
    props = getattr(modifier, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        inp = getattr(props.inputs, identifier, None)
        if inp is not None and hasattr(inp, "value"):
            try:
                return inp.value
            except Exception:
                pass

    # Blender 5.0–5.1 fallback
    try:
        return modifier[identifier]
    except Exception:
        pass

    node_group = getattr(modifier, "node_group", None)
    if node_group is not None:
        for item in node_group.interface.items_tree:
            if item.item_type == "SOCKET" and item.identifier == identifier and hasattr(item, "default_value"):
                return item.default_value
    return default


def set_modifier_input(modifier: Any, socket_name: str, value: Any) -> bool:
    """Set a Geometry Nodes modifier input by interface socket name across Blender 5.0–5.3+ and refresh depsgraph."""
    identifier = _find_modifier_socket_identifier(modifier, socket_name)
    if not identifier:
        return False

    updated = False
    # Blender 5.2+/5.3 RNA properties path (required where direct modifier["Socket_X"] raises TypeError)
    props = getattr(modifier, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        inp = getattr(props.inputs, identifier, None)
        if inp is not None and hasattr(inp, "value"):
            try:
                inp.value = value
                updated = True
            except Exception:
                pass

    # Blender 5.0–5.1 fallback
    if not updated:
        try:
            modifier[identifier] = value
            updated = True
        except Exception:
            pass

    # Last-resort fallback: update default value on the dedicated node group socket itself
    if not updated:
        node_group = getattr(modifier, "node_group", None)
        if node_group is not None:
            for item in node_group.interface.items_tree:
                if item.item_type == "SOCKET" and item.identifier == identifier and hasattr(item, "default_value"):
                    try:
                        item.default_value = value
                        updated = True
                        break
                    except Exception:
                        pass

    if updated:
        owner = getattr(modifier, "id_data", None)
        if owner is not None and hasattr(owner, "update_tag"):
            try:
                owner.update_tag()
            except Exception:
                pass
    return updated


def get_or_create_collection(name: str, parent: Any | None = None):
    """Retrieve or create a collection and link it to parent (or active scene root)."""
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    target_parent = parent if parent is not None else bpy.context.scene.collection
    if col.name not in target_parent.children:
        target_parent.children.link(col)
    return col


def clear_collection_objects(collection: Any) -> None:
    """Remove all objects and nested sub-collections owned by a biome collection."""
    for child_col in list(collection.children):
        clear_collection_objects(child_col)
        collection.children.unlink(child_col)
        if child_col.users == 0:
            bpy.data.collections.remove(child_col)

    for obj in list(collection.objects):
        collection.objects.unlink(obj)
        if obj.users == 0:
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None and data.users == 0:
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
                elif isinstance(data, bpy.types.Curve):
                    bpy.data.curves.remove(data)
                elif isinstance(data, bpy.types.Camera):
                    bpy.data.cameras.remove(data)
                elif isinstance(data, bpy.types.Light):
                    bpy.data.lights.remove(data)


def link_object_exclusively(obj: Any, collection: Any) -> None:
    """Link an object only to the given collection."""
    for existing in list(obj.users_collection):
        existing.objects.unlink(obj)
    if obj.name not in collection.objects:
        collection.objects.link(obj)


def rgba(rgb: tuple[float, float, float], alpha: float = 1.0) -> tuple[float, float, float, float]:
    return (float(rgb[0]), float(rgb[1]), float(rgb[2]), float(alpha))
