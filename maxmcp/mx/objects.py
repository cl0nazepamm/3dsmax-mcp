"""mx objects helpers: create, find, select, parent, clone and delete scene nodes."""

from __future__ import annotations

import re
from typing import Any, Sequence

from ._natural import Result, flat, holds_object, own
from ._node import Node, to_node
from ._runtime import MaxToolError, _sdk_module, call, node_handle, node_name, require_sdk

_MISSING = object()

__all__ = [
    "box",
    "sphere",
    "cylinder",
    "cone",
    "torus",
    "tube",
    "plane",
    "text",
    "dummy",
    "group",
    "create",
    "get",
    "find",
    "agents",
    "scene",
    "selection",
    "delete",
    "clone",
    "parent",
    "select",
    "params",
]

Vec3 = Sequence[float]


def _list(value: Vec3 | None) -> list[float] | None:
    return list(value) if value is not None else None


_BOXES = frozenset({"box", "chamferbox", "plane", "pyramid"})
_ROUNDS = frozenset({"cylinder", "chamfercyl", "capsule", "oiltank", "spindle"})
_BALLS = frozenset({"sphere", "geosphere"})
_FIELDS = ("length", "width", "height", "depth", "radius", "radius1", "radius2", "fillet", "capheight")


def _folded(name: Any) -> str:
    return "".join(ch for ch in str(name).lower() if ch not in " _-")


def _sized(kind: str, size: Any) -> dict[str, float] | None:
    """The dimensions `size` (one number, or its extent along x, y and z) means for the class, or None."""
    x, y, z = (size,) * 3 if isinstance(size, (int, float)) else (*size, *(size[-1],) * 3)[:3]
    if kind == "plane":
        return {"width": x, "length": y}
    if kind == "pyramid":
        return {"width": x, "depth": y, "height": z}
    if kind in _BOXES:
        return {"width": x, "length": y, "height": z}
    if kind in _ROUNDS:
        return {"radius": max(x, y) / 2, "height": z}
    if kind in _BALLS:
        return {"radius": max(x, y, z) / 2}
    return None


def create(
    type: str,  # noqa: A002 - tool argument name
    name: str | None = None,
    params: dict[str, Any] | str | None = None,
    pos: Vec3 | None = None,
    pos_mode: str | None = None,
    *,
    rot: Vec3 | None = None,
    scale: float | Vec3 | None = None,
    size: float | Vec3 | None = None,
    parent: Any = None,  # noqa: A002
    layer: str | None = None,
    material: Any = None,
    color: Any = None,
    **more: Any,
) -> Node:
    """Create an object of any class (Teapot, Tube, ChamferBox, Point, ...) and return its node.

    mx.create("ChamferBox", "Seat", size=(40, 40, 6), fillet=1, pos=(0, 0, 45), rot=(0, 0, 30), color="#884422")

    Every other argument is a parameter of the class (radius=5, sides=32), as params={name: value} also gives them;
    mx.params(class_name=type) lists them. pos_mode: ground (default: pos is the bottom center of the bounds),
    center, or pivot. rot is in degrees, scale a number or (x, y, z), size the extent along x, y and z. layer is
    made when it is missing. material: a material, the name of one in the scene, or a color. color ("#rrggbb" or
    0-1 floats): a material of that color, and the same color in the viewport.
    """
    from .shading import paint

    kind = _folded(type)
    values = {key: value for key, value in more.items() if value is not None}
    if size is not None:
        sized = _sized(kind, size)
        values.update({"size": size} if sized is None else {key: v for key, v in sized.items() if key not in values})
    fields = {key: values.pop(key) for key in _FIELDS if values.get(key) is not None}
    if values and isinstance(params, str):
        raise ValueError("pass params as a dict together with " + ", ".join(values))
    turned = rot is not None or scale is not None
    node = to_node(call(
        "create_object", type=type, name=name, params={**(params or {}), **values} if values else params,
        pos=None if turned else _list(pos), pos_mode=None if turned else pos_mode, **fields,
    ))
    if turned:
        _turn(node, rot, scale)
        if pos is not None:
            _place(node, pos, pos_mode)
    if color is not None and material is None:
        material = color
    if material is not None:
        paint(node, material)
    if color is not None:
        _tint(node, color)
    if layer is not None:
        _to_layer(node, layer)
    if parent is not None:
        _attach(node, parent)
    return node


def _turn(node: Any, rot: Vec3 | None, scale: float | Vec3 | None) -> None:
    factors = [scale] * 3 if isinstance(scale, (int, float)) else _list(scale)
    if not isinstance(node, Node):
        if rot is not None:
            node.rot = tuple(rot)
        if factors is not None:
            node.scale = tuple(factors)
        return
    call("transform_object", name=node, rotate=_list(rot), scale=factors)


def _place(node: Any, pos: Vec3, pos_mode: str | None) -> None:
    """Put the node at pos as pos_mode reads it, whatever its rotation and scale."""
    mode, box = (pos_mode or "ground").strip().lower(), node.bbox
    if mode not in ("ground", "center", "pivot"):
        raise ValueError(f"pos_mode must be ground, center or pivot, not {pos_mode!r}")
    if mode == "pivot" or box is None:
        node.pos = tuple(pos)
        return
    middle = box.center
    low = box.min[2] if mode == "ground" else middle[2]
    node.pos = node.pos + (pos[0] - middle[0], pos[1] - middle[1], pos[2] - low)


def _tint(node: Any, color: Any) -> None:
    from .shading import on_screen

    if not isinstance(node, Node):
        node.color = color if isinstance(color, str) else tuple(on_screen(color))
        return
    call("set_object_property", name=node, property="wirecolor",
         value="(color " + " ".join(str(round(part * 255)) for part in on_screen(color)) + ")")


def _to_layer(node: Any, layer: Any) -> None:
    if not isinstance(node, Node):
        node.layer = layer
        return
    name = node_name(layer)
    ref = f"(for n in objects where getHandleByAnim n == {node.handle or 0}L collect n)[1]"
    call("execute_maxscript", code=(
        f"(local l = LayerManager.getLayerFromName {quoted(name)}\n"
        f"if l == undefined do l = LayerManager.newLayerFromName {quoted(name)}\nl.addnode {ref}\nl.name)"))


def _attach(node: Any, parent: Any) -> None:  # noqa: A002
    if not isinstance(node, Node):
        node.parent = parent
        return
    call("set_parent", children=[node_name(node)], parent=node_name(parent))


def quoted(text: str) -> str:
    """A MAXScript string literal."""
    from ..core.maxscript import safe_string

    return f'"{safe_string(text)}"'


def box(
    name: str | None = None,
    width: float | None = None,
    length: float | None = None,
    height: float | None = None,
    pos: Vec3 | None = None,
    pos_mode: str | None = None,
    **more: Any,
) -> Node:
    """Create a Box: width along x, length along y, height up; or size=(x, y, z).

    more: rot, scale, parent, layer, material, color and any other parameter, as mx.create takes them.
    """
    return create("Box", name, pos=pos, pos_mode=pos_mode, width=width, length=length, height=height, **more)


def sphere(name: str | None = None, radius: float | None = None, pos: Vec3 | None = None,
           pos_mode: str | None = None, **more: Any) -> Node:
    """Create a Sphere standing on pos; pos_mode="center" puts its middle there. more: as mx.create takes."""
    return create("Sphere", name, pos=pos, pos_mode=pos_mode, radius=radius, **more)


def cylinder(name: str | None = None, radius: float | None = None, height: float | None = None,
             pos: Vec3 | None = None, pos_mode: str | None = None, **more: Any) -> Node:
    """Create an upright Cylinder. more: sides, and what mx.create takes (rot, color, ...)."""
    return create("Cylinder", name, pos=pos, pos_mode=pos_mode, radius=radius, height=height, **more)


def cone(name: str | None = None, radius1: float | None = None, radius2: float | None = None,
         height: float | None = None, pos: Vec3 | None = None, pos_mode: str | None = None, **more: Any) -> Node:
    """Create a Cone: radius1 at the base, radius2 at the top (0 for a point). more: as mx.create takes."""
    return create("Cone", name, pos=pos, pos_mode=pos_mode, radius1=radius1, radius2=radius2, height=height, **more)


def torus(name: str | None = None, radius1: float | None = None, radius2: float | None = None,
          pos: Vec3 | None = None, pos_mode: str | None = None, **more: Any) -> Node:
    """Create a Torus: radius1 to the middle of the ring, radius2 the ring's own. more: as mx.create takes."""
    return create("Torus", name, pos=pos, pos_mode=pos_mode, radius1=radius1, radius2=radius2, **more)


def tube(name: str | None = None, radius1: float | None = None, radius2: float | None = None,
         height: float | None = None, pos: Vec3 | None = None, pos_mode: str | None = None, **more: Any) -> Node:
    """Create a Tube, a hollow cylinder: radius1 outside, radius2 inside. For a pipe along a path, mx.sweep."""
    return create("Tube", name, pos=pos, pos_mode=pos_mode, radius1=radius1, radius2=radius2, height=height, **more)


def plane(name: str | None = None, width: float | None = None, length: float | None = None,
          pos: Vec3 | None = None, pos_mode: str | None = None, **more: Any) -> Node:
    """Create a flat Plane facing up: width along x, length along y. more: lsegs, wsegs, as mx.create takes."""
    return create("Plane", name, pos=pos, pos_mode=pos_mode, width=width, length=length, **more)


def text(name: str | None = None, text: str = "Text", size: float = 100, extrude: float = 0,
         pos: Vec3 | None = None, pos_mode: str | None = None, font: str | None = None, **more: Any) -> Node:
    """Create text lying on the ground, read from above; rot=(90, 0, 0) stands it up facing the front.

    mx.text("Sign", "OPEN", size=20, extrude=2, rot=(90, 0, 0)). extrude makes it solid; 0 leaves splines.
    """
    place = {key: more.pop(key) for key in ("rot", "scale", "parent", "layer", "material", "color") if key in more}
    values = {"text": text, "size": size, **more}
    if font:
        values["font"] = font
    node = create("Text", name, values)
    if extrude:
        call("add_modifier", name=node, modifier="Extrude", params={"amount": extrude})
    if pos is not None or place:
        _finish(node, pos, pos_mode, **place)
    return node


def _finish(node: Any, pos: Vec3 | None = None, pos_mode: str | None = None, rot: Vec3 | None = None,
            scale: float | Vec3 | None = None, parent: Any = None, layer: str | None = None,  # noqa: A002
            material: Any = None, color: Any = None) -> Any:
    """What mx.create does after it made a node, for one made another way."""
    from .shading import paint

    if rot is not None or scale is not None:
        _turn(node, rot, scale)
    if pos is not None:
        _place(node, pos, pos_mode)
    if material is not None or color is not None:
        paint(node, color if material is None else material)
    if color is not None:
        _tint(node, color)
    if layer is not None:
        _to_layer(node, layer)
    if parent is not None:
        _attach(node, parent)
    return node


def dummy(name: str | None = None, pos: Vec3 | None = None, size: float = 10, **more: Any) -> Node:
    """Create a Dummy helper centered on pos, to parent things to: arm.parent = mx.dummy("Pivot", (0, 0, 50))."""
    return create("Dummy", name, {"boxsize": [size] * 3}, pos=pos, pos_mode="pivot", **more)


def group(targets: Any, name: str = "Group") -> Node:
    """Group nodes under a new group head and return it: mx.group([seat, back, legs], "Chair").

    Move or turn the head and the members follow. mx.tools.manage_groups opens, attaches and ungroups.
    """
    nodes = flat([targets])
    if not nodes:
        raise ValueError("group takes at least one node")
    sdk = _sdk_module()
    if sdk is not None:
        return sdk.nodes[sdk.groups.new(nodes, name).handle]
    return to_node(call("inspect_object", name=_group_name(
        call("manage_groups", action="create", name=name, names=[node_name(node) for node in nodes]), name)))


def _group_name(result: Any, name: str) -> str:
    return str(result.get("group") or result.get("name") or name) if isinstance(result, dict) else name


def get(name: Node | str, default: Any = _MISSING) -> Any:
    """An existing node by name, verified with inspect_object.

    Raises MaxToolError(NOT_FOUND) if missing, unless `default` is given (e.g. mx.get("Lamp", None)).
    """
    try:
        return to_node(call("inspect_object", name=node_name(name)))
    except MaxToolError as exc:
        if default is not _MISSING and exc.code == "NOT_FOUND":
            return default
        raise


def agents() -> dict[str, list[Node]]:
    """The objects each agent made in this scene: {"chairs": [nodes], "main agent": [nodes]}.

    For the agent that puts their work together: mx.capture(mx.agents()["chairs"]), mx.bbox(mx.agents()["lights"]).
    An agent is the name a script was sent with (run_python agent=).
    """
    from ..inmax import crew

    return crew.objects(require_sdk("mx.agents"))


def find(
    pattern: str | None = None,
    class_name: str | None = None,
    layer: str | None = None,
    roots_only: bool | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> list[Node] | dict[str, Any]:
    """Nodes matching the filters (query_scene action=filter): mx.find("Wall*", class_name="Box").

    All of them, unless limit says how many. Give at least one filter (pattern="*" lists all): with none the
    tool's scene summary is returned unchanged.
    """
    def page(start: int | None) -> Any:
        return call("query_scene", action="filter", pattern=pattern, class_name=class_name, layer=layer,
                    roots_only=roots_only, limit=limit, offset=start)

    result = page(offset)
    objects = result.get("objects") if isinstance(result, dict) else None
    if not isinstance(objects, list):
        return result
    more = objects
    while limit is None and more and (offset or 0) + len(objects) < result.get("totalMatched", 0):
        more = page((offset or 0) + len(objects)).get("objects") or []
        objects = objects + more
    return [to_node(entry) for entry in objects]


class Scene(Result):
    """scene()'s reply. As a dict it is the overview; looped over, it is the scene's nodes."""

    __slots__ = ()

    def __iter__(self) -> Any:
        return iter(self.nodes)

    def __len__(self) -> int:
        return len(self.nodes)

    def __bool__(self) -> bool:
        return True

    @property
    def nodes(self) -> list[Any]:
        module = _sdk_module()
        return list(module.nodes) if module is not None else find("*")

    objects = nodes

    @property
    def name(self) -> str:
        """The scene file's name, "" for one never saved."""
        return str(call("execute_maxscript", code="maxFileName"))


def scene(max_roots: int | None = None) -> Any:
    """The scene: its nodes in a loop, and an overview (counts, classes, materials, modifiers, layers, roots).

    for node in mx.scene(): ...      every node, also as .nodes; .name is the file's name
    print(mx.scene())                the overview, whose keys read as attributes too
    """
    return Scene(call("query_scene", action="overview", max_roots=max_roots))


def selection(detail: str | None = None, max_items: int | None = None) -> list[Node]:
    """The currently selected nodes (query_scene action=selection; detail=compact|full)."""
    result = call("query_scene", action="selection", detail=detail, max_items=max_items)
    entries = result if isinstance(result, list) else (result or {}).get("objects", [])
    return [to_node(entry) for entry in entries]


def delete(*targets: Any, dry_run: bool | None = None) -> Any:
    """Delete nodes: mx.delete(a, "Box001") or mx.delete([a, b])."""
    targets = flat(targets)
    if not targets:
        return {"deleted": []}
    handles = [node_handle(t) for t in targets if node_handle(t)]
    names = [node_name(t) for t in targets if not node_handle(t)]
    return call("delete_objects", names=names or None, handles=handles or None, dry_run=dry_run)


def clone(
    target: Node | str,
    mode: str | None = None,
    offset: Vec3 | None = None,
    count: int | None = None,
) -> list[Node]:
    """Clone one node and return the new Nodes.

    mode: copy (default), instance or reference; count new copies, each offset * (1..count) from the original.
    """
    sdk = _sdk_module()
    if sdk is not None:  # by the node itself: a copy often shares its name with others
        node, step = to_node({"name": node_name(target), "handle": node_handle(target)}), list(offset or (0, 0, 0))
        return [node.clone(mode or "copy", offset=tuple(part * i for part in step)) for i in range(1, (count or 1) + 1)]
    result = call("clone_objects", names=[node_name(target)], mode=mode, offset=_list(offset), count=count)
    cloned, handles = result.get("cloned", []), result.get("handles") or []
    if len(handles) != len(cloned):
        handles = [None] * len(cloned)
    nodes = result.get("nodes") or [{"name": name, "handle": handle} for name, handle in zip(cloned, handles)]
    return [to_node(entry) for entry in nodes]


def parent(child: Any, parent: Node | str | None) -> Any:  # noqa: A002 - tool argument name
    """Parent child (or a list of them) under parent, in place; parent=None unparents."""
    return call(
        "set_parent",
        children=[node_name(one) for one in flat([child])],
        parent=node_name(parent) if parent is not None else None,
    )


def select(
    *targets: Any,
    pattern: str | None = None,
    class_name: str | None = None,
    all: bool | None = None,  # noqa: A002 - tool argument name
) -> Any:
    """Select nodes (or a list of them), by pattern, by class or all; select() clears the selection."""
    sdk = _sdk_module()
    if sdk is not None and targets and not (pattern or class_name or all):  # the nodes themselves, whatever their names
        sdk.selection.set([to_node({"name": node_name(t), "handle": node_handle(t)}) for t in flat(targets)])
        return {"selected": len(sdk.selection)}
    return call(
        "select_objects",
        names=[node_name(t) for t in flat(targets)],
        pattern=pattern,
        class_name=class_name,
        all=all,
    )


class _Described(dict):
    """A parameters result. Its list is under "params"; "parameters" finds it too, since a
    .get("parameters", []) that quietly came back empty reads as a class with no parameters."""

    def __missing__(self, key: str) -> Any:
        if key == "parameters" and "params" in self:
            return self["params"]
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "parameters" and "params" in self:
            return self["params"]
        return super().get(key, default)


def _described(result: Any) -> Any:
    return _Described(result) if isinstance(result, dict) and "params" in result else result


def _carrier(node: Any, path: str) -> Any:
    """What a parameter path names, as the sdk has it."""
    first, *slots = re.findall(r"[^.\[\]]+(?:\[[^\]]*\])?", path) or ["object"]
    kind, _, which = first.rstrip("]").partition("[")
    if kind == "object" and not which:
        found = node
    elif kind == "material":
        found = node.material.sub_materials[int(which) - 1] if which else node.material
    elif kind == "modifiers" and which:
        found = (node.modifiers[int(which) - 1] if which.isdigit() else
                 next(m for m in node.modifiers if which.lower() in (m.name.lower(), m.class_name.lower())))
    else:
        raise LookupError(path)
    for slot in slots:
        found = getattr(found.params, slot)
    if found is None:
        raise LookupError(path)
    return found


def params(
    target: Node | str | None = None,
    path: str = "object",
    values: dict[str, Any] | None = None,
    *,
    class_name: str | None = None,
    kind: str | None = None,
    names: list[str] | None = None,
    query: str | None = None,
    offset: int | None = None,
    **set_values: Any,
) -> Any:
    """Describe, read or set the parameters of anything a node carries, or of a class (parameters).

    mx.params(node, "modifiers[Bend]")                    -> {"params": [{"name", "type", "value",
                                                            "default", "range", "choices", "label"},
                                                            ...], "total": n}
    mx.params(node, "modifiers[Bend]", {"BendAngle": 30, "BendAxis": "x"})  -> readback in ["values"]
    mx.params(node, "material", base_color_map={"class": "Noise", "params": {"size": 4}})
    mx.params(node, "material.base_color_map", names=["size"])               -> {"values": {...}}
    mx.params(class_name="Lathe", kind="modifier")        -> before any instance exists

    path: object | modifiers[<name, class or 1-based position>] | material | material[2] |
    transform | node, then .<map slot or subanim> (material.base_color_map, modifiers[Bend].gizmo).
    Values: degrees, type percent 0-100, a float as stored, colors 0-1 or "#rrggbb", choice names, transforms as
    {"position", "rotation", "scale"}, map slots as {"class": ..., "params": {...}}.
    """
    merged = dict(values or {})
    merged.update(set_values)
    if class_name is not None:
        if merged or names:
            raise ValueError("class_name describes a class; set or get on a node and path")
        return _described(call("parameters", action="describe", class_name=class_name, kind=kind, query=query,
                               offset=offset))
    if target is None:
        raise ValueError("pass a node (or name), or class_name=... to describe a class")
    handle = node_handle(target)
    selector: dict[str, Any] = {"handle": handle} if handle else {"name": node_name(target)}
    if merged:
        # A map itself has no form a tool call can carry: the sdk puts it in its slot.
        held = {key: own(value) for key, value in merged.items() if holds_object(own(value))} if _sdk_module() else {}
        plainly = {key: value for key, value in merged.items() if key not in held}
        reply = call("parameters", action="set", path=path, values=plainly, **selector) if plainly else None
        if not held:
            return reply
        from .shading import _slot

        try:
            carrier = _carrier(to_node({"name": node_name(target), "handle": handle}), path)
        except (LookupError, StopIteration, ValueError, AttributeError):
            raise ValueError(f"{path!r} names nothing here that takes {', '.join(held)}") from None
        for key, value in held.items():
            setattr(carrier.params, key, _slot(value))
        put = call("parameters", action="get", path=path, names=list(held), **selector)
        if reply is None:
            return {**put, "set": len(held)}
        return {**reply, "set": reply.get("set", 0) + len(held), "values": {**reply.get("values", {}), **put.get("values", {})}}
    if names:
        return call("parameters", action="get", path=path, names=list(names), **selector)
    return _described(call("parameters", action="describe", path=path, query=query, offset=offset, **selector))
