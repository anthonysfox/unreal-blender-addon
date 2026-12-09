"""Blender 5.0–5.3+ safe node-graph DSL, socket/modifier utilities, logging, and datablock cleanup."""

from __future__ import annotations

import logging
from typing import Any

import bpy

logger = logging.getLogger("ai_biome_composer")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("[AI Biome Composer] %(levelname)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class NodeGraph:
    """Concise, Blender 5.x-safe shader & Geometry Nodes graph builder with index-safe MixShader helpers."""

    def __init__(self, tree: Any) -> None:
        self.tree = tree
        self.nodes = tree.nodes
        self.links = tree.links
        self._cursor_x = 0.0
        self._cursor_y = 0.0

    def _next_loc(self, loc: tuple[float, float] | None) -> tuple[float, float]:
        if loc is not None:
            self._cursor_x, self._cursor_y = float(loc[0]), float(loc[1])
            return self._cursor_x, self._cursor_y
        self._cursor_x += 200.0
        return self._cursor_x, self._cursor_y

    def add(self, node_type: str, loc: tuple[float, float] | None = None, label: str = "") -> Any:
        nd = self.nodes.new(node_type)
        nd.location = self._next_loc(loc)
        if label:
            nd.label = label
        return nd

    def link(self, src: Any, dst: Any) -> Any:
        return self.links.new(src, dst)

    def _bind(self, sock: Any, val: Any) -> None:
        if hasattr(val, "node"):
            self.links.new(val, sock)
        else:
            sock.default_value = val

    def math(
        self,
        op: str,
        a: Any,
        b: Any = None,
        clamp: bool = False,
        loc: tuple[float, float] | None = None,
    ) -> Any:
        nd = self.add("ShaderNodeMath", loc=loc)
        nd.operation = op
        nd.use_clamp = clamp
        self._bind(nd.inputs[0], a if hasattr(a, "node") else float(a))
        if b is not None:
            self._bind(nd.inputs[1], b if hasattr(b, "node") else float(b))
        return nd.outputs["Value"]

    def madd(self, a: Any, b: Any, c: Any, clamp: bool = False, loc: tuple[float, float] | None = None) -> Any:
        nd = self.add("ShaderNodeMath", loc=loc)
        nd.operation = "MULTIPLY_ADD"
        nd.use_clamp = clamp
        for idx, val in enumerate((a, b, c)):
            self._bind(nd.inputs[idx], val if hasattr(val, "node") else float(val))
        return nd.outputs["Value"]

    def map_range(
        self,
        val: Any,
        fmin: Any = 0.0,
        fmax: Any = 1.0,
        tmin: Any = 0.0,
        tmax: Any = 1.0,
        smooth: bool = False,
        clamp: bool = True,
        loc: tuple[float, float] | None = None,
    ) -> Any:
        nd = self.add("ShaderNodeMapRange", loc=loc)
        nd.clamp = clamp
        if smooth:
            nd.interpolation_type = "SMOOTHSTEP"
        self._bind(nd.inputs["Value"], val if hasattr(val, "node") else float(val))
        self._bind(nd.inputs["From Min"], fmin if hasattr(fmin, "node") else float(fmin))
        self._bind(nd.inputs["From Max"], fmax if hasattr(fmax, "node") else float(fmax))
        self._bind(nd.inputs["To Min"], tmin if hasattr(tmin, "node") else float(tmin))
        self._bind(nd.inputs["To Max"], tmax if hasattr(tmax, "node") else float(tmax))
        return nd.outputs["Result"]

    def mix(
        self,
        data_type: str,
        fac: Any,
        a: Any,
        b: Any,
        blend_type: str = "MIX",
        clamp_factor: bool = True,
        loc: tuple[float, float] | None = None,
    ) -> Any:
        nd = self.add("ShaderNodeMix", loc=loc)
        nd.data_type = data_type
        if data_type == "RGBA":
            nd.blend_type = blend_type
        nd.clamp_factor = clamp_factor
        sock_t = "RGBA" if data_type == "RGBA" else ("VECTOR" if data_type == "VECTOR" else "VALUE")
        self._bind(get_socket(nd.inputs, "Factor", socket_type="VALUE"), fac if hasattr(fac, "node") else float(fac))
        self._bind(get_socket(nd.inputs, "A", socket_type=sock_t), a)
        self._bind(get_socket(nd.inputs, "B", socket_type=sock_t), b)
        return get_socket(nd.outputs, "Result", socket_type=sock_t)

    def mix_shader(self, fac: Any, shader_a: Any, shader_b: Any, loc: tuple[float, float] | None = None) -> Any:
        """Create a ShaderNodeMixShader wired strictly by socket index (0=Fac, 1=ShaderA, 2=ShaderB)."""
        nd = self.add("ShaderNodeMixShader", loc=loc)
        self._bind(nd.inputs[0], fac if hasattr(fac, "node") else float(fac))
        self.links.new(shader_a, nd.inputs[1])
        self.links.new(shader_b, nd.inputs[2])
        return nd.outputs["Shader"]

    def compare(
        self,
        op: str,
        a: Any,
        b: Any,
        data_type: str = "FLOAT",
        loc: tuple[float, float] | None = None,
    ) -> Any:
        nd = self.add("FunctionNodeCompare", loc=loc)
        nd.data_type = data_type
        nd.operation = op
        sock_t = "INT" if data_type == "INT" else ("VECTOR" if data_type == "VECTOR" else "VALUE")
        self._bind(get_socket(nd.inputs, "A", socket_type=sock_t), a)
        self._bind(get_socket(nd.inputs, "B", socket_type=sock_t), b)
        return nd.outputs["Result"]

    def bool_math(self, op: str, a: Any, b: Any = None, loc: tuple[float, float] | None = None) -> Any:
        nd = self.add("FunctionNodeBooleanMath", loc=loc)
        nd.operation = op
        self.links.new(a, nd.inputs[0])
        if b is not None:
            self.links.new(b, nd.inputs[1])
        return nd.outputs["Boolean"]

    def named_attr(self, name: str, data_type: str = "FLOAT", loc: tuple[float, float] | None = None) -> Any:
        nd = self.add("GeometryNodeInputNamedAttribute", loc=loc)
        nd.data_type = data_type
        nd.inputs["Name"].default_value = name
        sock_t = "BOOLEAN" if data_type == "BOOLEAN" else ("VECTOR" if data_type == "FLOAT_VECTOR" else "VALUE")
        return get_socket(nd.outputs, "Attribute", socket_type=sock_t)

    def noise(
        self,
        vector: Any = None,
        scale: float = 1.0,
        detail: float = 4.0,
        roughness: float = 0.5,
        distortion: float = 0.0,
        noise_type: str | None = None,
        loc: tuple[float, float] | None = None,
    ) -> Any:
        nd = self.add("ShaderNodeTexNoise", loc=loc)
        if noise_type:
            set_enum_safe(nd, "noise_type", (noise_type, "FBM"))
        nd.inputs["Scale"].default_value = scale
        nd.inputs["Detail"].default_value = detail
        nd.inputs["Roughness"].default_value = roughness
        if "Distortion" in nd.inputs:
            nd.inputs["Distortion"].default_value = distortion
        if vector is not None:
            self.links.new(vector, nd.inputs["Vector"])
        return nd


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


def sweep_orphaned_biome_datablocks(prefix: str = "AI_Biome") -> dict[str, int]:
    """Remove zero-user AI_Biome* materials, node groups, meshes, curves, cameras, and lights to prevent session leaks."""
    counts: dict[str, int] = {}
    stores = (
        ("node_groups", bpy.data.node_groups),
        ("materials", bpy.data.materials),
        ("meshes", bpy.data.meshes),
        ("curves", bpy.data.curves),
        ("cameras", bpy.data.cameras),
        ("lights", bpy.data.lights),
    )
    for label, store in stores:
        removed = 0
        for db in list(store):
            name = getattr(db, "name", "")
            if db.users == 0 and (name.startswith(prefix) or name.startswith("AI_Tree_Skin")):
                try:
                    store.remove(db)
                    removed += 1
                except Exception as exc:
                    logger.debug("Could not sweep %s '%s': %s", label, name, exc)
        if removed:
            counts[label] = removed
    return counts


def rgba(rgb: tuple[float, float, float], alpha: float = 1.0) -> tuple[float, float, float, float]:
    return (float(rgb[0]), float(rgb[1]), float(rgb[2]), float(alpha))
