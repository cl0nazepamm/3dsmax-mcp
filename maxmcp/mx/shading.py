"""mx shading helpers: materials, and render_setup for lights, cameras and renders."""

from __future__ import annotations

from typing import Any, Iterable

from ..core.coerce import light_kind
from ._natural import flat, holds_object, is_node, own
from ._node import Node, to_node
from ._runtime import MaxToolError, _sdk_module, answers, call, node_handle, node_name, require_sdk, warn

__all__ = [
    "material",
    "light",
    "camera",
    "sun",
    "render",
    "share_material",
    "set_material",
    "set_material_properties",
    "materials",
    "render_setup",
]

def _names_handles(targets: Node | str | Iterable[Node | str]) -> tuple[list[str] | None, list[int] | None]:
    names: list[str] = []
    handles: list[int] = []
    for target in flat([targets]):
        handle = node_handle(target)
        if handle:
            handles.append(handle)
        else:
            names.append(node_name(target))
    return names or None, handles or None


def _typed(value: Any) -> Any:
    """A Python value as JSON for the parameter model; tuples become lists."""
    return list(value) if isinstance(value, tuple) else value


def _material_target(target: Node | str) -> dict[str, Any]:
    handle = node_handle(target)
    return {"handle": handle} if handle else {"name": node_name(target)}


def rgb(color: Any) -> list[float]:
    """(r, g, b) as 0-1 floats out of "#rrggbb", "#rgb" or three 0-1 floats."""
    if isinstance(color, str):
        digits = color.strip().lstrip("#")
        if len(digits) == 3:
            digits = "".join(digit * 2 for digit in digits)
        try:
            if len(digits) != 6:
                raise ValueError
            return [int(digits[k:k + 2], 16) / 255 for k in (0, 2, 4)]
        except ValueError:
            raise ValueError(f"{color!r} is not a color; write '#rrggbb' or (r, g, b) as 0-1 floats") from None
    parts = [float(part) for part in own(color)][:3]
    if len(parts) != 3 or min(parts) < 0 or max(parts) > 1:
        raise ValueError(f"a color is three 0-1 floats (divide 0-255 values by 255) or '#rrggbb', not {color!r}")
    return parts


def _linear(part: float) -> float:
    return part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4


def on_screen(color: Any) -> list[float]:
    """A color as a screen shows it, 0-1: "#rrggbb" is that already, numbers are scene-linear."""
    if isinstance(color, str):
        return rgb(color)
    return [min(1.0, part * 12.92 if part <= 0.0031308 else 1.055 * part ** (1 / 2.4) - 0.055) for part in rgb(color)]


def in_scene(color: Any) -> list[float]:
    """A color as a parameter holds it, scene-linear: "#rrggbb" is converted, numbers are that already."""
    if not isinstance(color, str):
        return rgb(color)
    sdk = _sdk_module()
    if hasattr(sdk, "scene_color"):
        return [float(part) for part in sdk.scene_color(_hex(color))]
    return [_linear(part) for part in rgb(color)]


def _hex(color: Any) -> str:
    """The "#rrggbb" a color shows as."""
    return "#" + "".join(f"{round(part * 255):02x}" for part in on_screen(color))


def _is_color(value: Any) -> bool:
    return (isinstance(value, str) and value.startswith("#")) or (
        isinstance(value, (list, tuple)) and len(value) in (3, 4)
        and all(isinstance(part, (int, float)) for part in value))


def _is_material(value: Any) -> bool:
    """An sdk Material (a node has a bbox, a material does not)."""
    return not isinstance(value, (str, list, tuple, dict)) and hasattr(value, "params") and not is_node(value)


def paint(targets: Any, look: Any) -> Any:
    """Give targets a material: a Material, the name of one in the scene, or a color."""
    look = own(look)
    if _is_color(look):
        color = _hex(look) if isinstance(look, str) else tuple(rgb(look))
        return material(targets, "PhysicalMaterial", _hex(look), {"base_color": color}) if _sdk_module() is None else (
            _assign(targets, color))
    return _assign(targets, look)


# Materials made here that sdk.materials may not list, by name: one that came off its objects, and with an _mx that
# lists only what objects wear, one on no object yet.
_made_here: dict[str, Any] = {}


def _remember(made: Any) -> Any:
    try:
        _made_here.pop(made.name, None)
        _made_here[made.name] = made
    except (AttributeError, RuntimeError, LookupError):
        return made
    while len(_made_here) > 200:
        del _made_here[next(iter(_made_here))]
    return made


def _known(name: str) -> Any:
    """What stands for the material of that name: the name when the sdk lists it, the material when it was made
    here and the sdk does not, else None."""
    if name in _sdk_module().materials:
        return name
    made = _made_here.get(name)
    try:
        return made if made is not None and made.name == name else None
    except (RuntimeError, LookupError):  # deleted since
        return None


def _slot(value: Any) -> Any:
    """A parameter value for the sdk: {"class": ..., "params": {...}} is a new map."""
    if isinstance(value, dict) and "class" in value:
        return _sdk_module().texmaps.new(value["class"], str(value.get("name") or ""),
                                         **{key: _slot(item) for key, item in (value.get("params") or {}).items()})
    return value


def _on_nothing(name: str, cls: str, values: Any) -> Any:
    """Make a material no object wears yet, or change the one of that name."""
    sdk = require_sdk("material without an object")
    if values and not isinstance(values, dict):
        raise ValueError("params is a dict")
    known = _known(name) if name and not cls else None
    if known is not None:
        found = sdk.materials[known] if isinstance(known, str) else known
        for key, value in (values or {}).items():
            setattr(found.params, key, _slot(value))
        return found
    made = sdk.materials.new(cls or "PhysicalMaterial", name,
                             **{key: _slot(value) for key, value in (values or {}).items()})
    return made if made.name in sdk.materials else _remember(made)


def _assign(targets: Any, look: Any) -> Any:
    """Put an existing material (or a color) on targets, inside 3ds Max."""
    if _sdk_module() is None:
        raise MaxToolError("material", {"code": "UNSUPPORTED", "message": (
            "outside 3ds Max a material is given by class and params, or copied from an object with "
            "mx.share_material(targets, source)")})
    if isinstance(look, str) and not look.startswith("#"):
        look = _known(look) or look
    out = None
    for target in flat([targets]):
        node = to_node({"name": node_name(target), "handle": node_handle(target)})
        node.material = look
        out = node.material
    return out


def _is_class(name: str) -> bool:
    return answers("parameters", action="describe", class_name=name, kind="material", limit=1)


def material(targets: Any = None, material_class: Any = "", material_name: str = "",
             params: dict[str, Any] | str = "", **more: Any) -> Any:
    """Give nodes a material and return it.

    mx.material(node, base_color="#cc2222", roughness=0.4)          a new PhysicalMaterial
    mx.material([a, b], "Red paint", base_color=(0.8, 0.1, 0.1))    the same, named
    mx.material(node, "ai_standard_surface", "Steel", {"metalness": 1})   any other class
    mx.material(node, "Red paint"), mx.material(node, other.material)     one the scene has
    mx.material(node, "#cc2222")                                    just a color
    steel = mx.material(name="Steel", metalness=1, roughness=0.3)   for no object yet: material=steel, or "Steel"

    params, or the keywords, are the material's parameters: colors "#rrggbb" as on screen, or 0-1 linear; a map in its slot as
    base_color_map={"class": "Bitmaptexture", "params": {"filename": path}}. mx.params(class_name=...,
    kind="material") lists them. Inside 3ds Max it returns the sdk material (.params, .name), outside the
    tool's report.
    """
    material_class = own(material_class)
    name = material_name or more.pop("name", "")
    if "color" in more:
        more.setdefault("base_color", more.pop("color"))
    if more and isinstance(params, str) and params:
        raise ValueError("pass params as a dict together with " + ", ".join(more))
    values: Any = {**(params or {}), **more} if not isinstance(params, str) or more else params
    look = material_class or (values.pop("cls", "") if isinstance(values, dict) else "")
    if look and not isinstance(look, str) or isinstance(look, str) and look.startswith("#"):
        if values or name:
            if not _is_color(look):
                raise ValueError("a material that exists takes its parameters from material.params")
            values, look = {"base_color": _hex(look) if isinstance(look, str) else rgb(look), **(values or {})}, ""
        elif targets is not None:
            return paint(targets, look)
        else:
            raise ValueError("say what to put it on, or give the new material a name")
    if targets is None:
        if look and not name and not _is_class(look):
            name, look = look, ""
        return _on_nothing(name, look, values)
    if (isinstance(targets, str) and not name and not set("*?") & set(targets) and _sdk_module() is not None
            and not answers("inspect_object", name=targets)):
        # A name no object has: the material's own.
        if values and (not look or _is_class(look)):
            if _known(targets) is None:
                warn(f"No object is named {targets!r}, so this is a new material of that name, on nothing yet; "
                     f"mx.material(nodes, {targets!r}) puts it on some.")
            return _on_nothing(targets, look, values)
        if not values and not look and _known(targets) is not None:
            return _on_nothing(targets, "", None)
    if look and not name and not _is_class(look):
        sdk = _sdk_module()
        if not values and sdk is not None and _known(look) is not None:
            return _assign(targets, look)
        if not values and sdk is not None:
            raise MaxToolError("material", {"code": "NOT_FOUND", "message": (
                f"{look!r} is neither a material class nor a material in the scene; give it a base_color to make "
                "one of that name")})
        name, look = look, ""
    names, handles = _names_handles(targets)
    maps: dict[str, Any] = {}
    if _sdk_module() is not None and isinstance(values, dict):
        maps = {key: value for key, value in ((key, own(value)) for key, value in values.items()) if holds_object(value)}
        values = {key: value for key, value in values.items() if key not in maps}
    report = call("assign_material", names=names, handles=handles, material_class=look or "PhysicalMaterial",
                  material_name=name, params=values)
    if _sdk_module() is None:
        return report
    first = flat([targets])[0]
    made = to_node({"name": node_name(first), "handle": node_handle(first)}).material
    for key, value in maps.items():
        setattr(made.params, key, _slot(value))
    return _remember(made)


def share_material(targets: Node | str | Iterable[Node | str], source: Node | str) -> Any:
    """Instance the source object's existing material onto targets (assign_material)."""
    names, handles = _names_handles(targets)
    if node_handle(source):
        return call("assign_material", names=names, handles=handles, source_handle=node_handle(source))
    return call("assign_material", names=names, handles=handles, source_name=node_name(source))


def set_material(target: Node | str, property: str, value: Any, sub_material_index: int = 0) -> Any:  # noqa: A002
    """Set one property on the target's material or sub-material (set_material_property).

    value: a Python value (0.5, [1, 0, 0], "#ff0000", a choice name, {"class": ..., "params": ...}
    for a map slot), read back in the reply; a string is otherwise MAXScript text.
    """
    return call("set_material_property", **_material_target(target), property=property,
                value=_typed(value), sub_material_index=sub_material_index)


def set_material_properties(target: Node | str, properties: dict[str, Any], sub_material_index: int = 0) -> Any:
    """Set several properties on the target's material in one call (set_material_properties)."""
    return call("set_material_properties", **_material_target(target),
                properties={key: _typed(v) for key, v in properties.items()},
                sub_material_index=sub_material_index)


def materials() -> Any:
    """List materials assigned to scene objects (get_materials)."""
    return call("get_materials")


def _made(report: Any, kind: str, name: str) -> Any:
    """The node render_setup made or updated, out of its report."""
    entry = report.get(kind) if isinstance(report, dict) else None
    if isinstance(entry, list):
        entry = entry[0] if entry else None
    found = entry.get("name") if isinstance(entry, dict) else None
    return to_node(call("inspect_object", name=found or name))


# The size of a light made without one, as a part of its distance from what it lights.
_LIGHT_SIZES = {"rectangle": {"width": 0.25, "height": 0.25}, "disk": {"radius": 0.125}, "sphere": {"radius": 0.03},
                "cylinder": {"radius": 0.02, "length": 0.25}}


def light(name: str = "", kind: str | None = None, pos: Any = None, target: Any = None, intensity: Any = None,
          unit: str | None = None, color: Any = None, kelvin: float | None = None, **more: Any) -> Any:
    """Create a light for the current renderer, or change the one of that name, and return its node (render_setup).

    mx.light("Lamp", radius=4, pos=(0, 0, 150), intensity=800, unit="lm", kelvin=2700)
    mx.light("Key", "rectangle", width=60, height=60, pos=(200, -200, 200), target=(0, 0, 50), intensity=4000)
    mx.light("Key", intensity=2500)                      an existing one: only what is given changes

    kind: sphere (a new light's default), rectangle, disk, cylinder or point. color as in mx.material. Unit lm
    (default), cd, nits or W. target is a point or a node to aim at; without one a new light shines down. A new light
    without its size gets one that suits its distance from the target or the ground. more: direction, preset
    ("led_bulb", "studio_key", ...), visible, and what mx.help("render_setup") lists.
    """
    exists = bool(name) and answers("inspect_object", name=name)
    name, size = name or "Light", more.pop("size", None)
    kind = light_kind(kind)
    if kind is None and not exists:
        kind = "sphere"
    if size is not None:  # (width, height), or one number: the side, or the diameter
        sides = [size, size] if isinstance(size, (int, float)) else list(size)
        more = {**({"width": sides[0], "height": sides[1]} if kind == "rectangle" or len(sides) > 1 else {"radius": sides[0] / 2}), **more}
    if not exists:
        at = _where(pos) or [0.0, 0.0, 0.0]
        aim = _where(target) or [at[0], at[1], 0.0]
        if target is None and kind in ("rectangle", "disk", "cylinder") and "direction" not in more:
            more["direction"] = [0, 0, -1]
        reach = sum((a - b) ** 2 for a, b in zip(at, aim)) ** 0.5 or 100.0
        for field, part in _LIGHT_SIZES.get(kind or "", {}).items():
            more.setdefault(field, reach * part)
    spec = {"name": name, "kind": kind, "position": _where(pos), "aim_at": _where(target),
            "intensity": intensity, "unit": unit, "kelvin": kelvin, "rgb": None if color is None else in_scene(color), **more}
    return _made(call("render_setup", lights=[_given(spec)]), "lights", name)


def camera(name: str = "Camera", pos: Any = None, target: Any = None, fov: float | None = None, **more: Any) -> Any:
    """Create or update a camera for the current renderer and return its node (render_setup).

    mx.camera("Cam", pos=(300, -400, 150), target=table, fov=45). target is a point, or a node: the middle of its
    bounds. more: ev, white_balance and the rest that mx.help("render_setup") lists.
    """
    spec = {"name": name, "position": _where(pos), "aim_at": _where(target), "fov": fov, **more}
    return _made(call("render_setup", camera=_given(spec)), "camera", name)


def sun(elevation: float | None = None, azimuth: float | None = None, intensity: float | None = None,
        **more: Any) -> Any:
    """Create or update the renderer's sun and sky (render_setup): mx.sun(elevation=35, azimuth=220).

    Degrees above the horizon, and clockwise from +Y (north). intensity is a multiplier, 1 the physical sun.
    """
    return call("render_setup", sun=_given({"elevation": elevation, "azimuth": azimuth, "intensity": intensity,
                                            **more}))


def render(camera: Any = None, size: Any = (1280, 720), output: str | None = None, quality: str = "",
           **more: Any) -> Any:
    """Render a still through a camera (the active view without one) and show it; returns the report with its file.

    mx.render("Cam", (1920, 1080), "C:/out/still.png"). Only when the user asked for a render: mx.capture() shows
    the viewport. One that outlives its wait comes back as {"status": "running", "job": ...}: wait again with
    mx.render_setup(job=...).
    """
    shot = {"camera": None if camera is None else node_name(camera), "size": list(size), "output": output, **more}
    return _rendered(call("render_setup", render=_given(shot), quality=quality or None))


def _rendered(report: Any) -> Any:
    """The report, its render's warning said beside the script's result too."""
    warning = ((report.get("render") if isinstance(report, dict) else None) or {}).get("warning")
    if warning:
        warn(warning)
    return report


def _given(spec: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in spec.items() if value is not None}


def _where(value: Any) -> list[float] | None:
    """A world point: (x, y, z), or the middle of a node's bounds."""
    if value is None:
        return None
    value = own(value)
    if isinstance(value, str) or is_node(value):
        from .placing import _node

        node = _node(value)
        box = node.bbox
        return list(node.pos if box is None else box.center)
    return [float(part) for part in value]


def render_setup(renderer: str = "", quality: str = "", settings: dict[str, Any] | None = None,
                 lights: list[dict[str, Any]] | None = None, sun: dict[str, Any] | None = None,
                 environment: dict[str, Any] | None = None, camera: dict[str, Any] | None = None,
                 render: dict[str, Any] | bool | None = None, distance_unit: str = "scene", job: str = "") -> Any:
    """Light, frame and render the scene with the same call on every renderer (render_setup).

    No arguments: what the renderer offers and what the scene has. mx.help("render_setup") is the manual.
    """
    return _rendered(call(
        "render_setup", renderer=renderer or None, quality=quality or None, settings=settings, lights=lights,
        sun=sun, environment=environment, camera=camera, render=render or None,
        distance_unit=None if distance_unit == "scene" else distance_unit, job=job or None))
