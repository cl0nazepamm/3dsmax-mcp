"""One engine for lights, sun, environment, camera, render settings and renders on any renderer.

Everything renderer-specific is data in a preset (_presets.py). This module turns neutral
specs into one native plugin_patch plan through the active preset's recipes (creation,
guarded edits, node transforms and the environment binding in one undo step, each value
verified by typed readback), and reads existing objects back through the same bindings.
"""

from __future__ import annotations

import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...core import jobs
from ...core.coerce import light_kind
from ..inspection import _plugin_schema as api
from . import _photometry as photo
from . import _presets as presets
from . import _textures as textures

# What a spec may say besides the recipe's own fields.
ENGINE_KEYS = {"name", "kind", "position", "aim_at", "direction", "up", "elevation", "azimuth", "intensity",
               "roll", "unit", "preset", "ev", "ev100", "iso", "shutter", "shutter_speed", "exposure_comp",
               "white_balance", "native", "replace", "sharing", "map", "objects"}
UNIT_ALIASES = photo.UNIT_ALIASES
PHOTOMETRIC = photo.PHOTOMETRIC_UNITS
FLOATS = {"float", "worldUnits", "angle", "percent", "colorChannel"}
INTS = {"int", "index", "radioIndex", "enum", "time"}
VECTORS = {"point2": 2, "point3": 3, "color": 3, "point4": 4, "color4": 4}
REFS = {"texturemap", "material", "node", "refTarget"}
DISTANCE_UNITS = {"mm": .001, "cm": .01, "m": 1., "in": .0254, "ft": .3048}
DEFAULT_NAMES = {"sun": "Sun", "moon": "Moon", "hdri": "Environment", "camera": "Camera"}
IDENTITY = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
MAX_LISTED = 40


def fail(code: str, message: str) -> Any:
    raise api.PluginGuardError(code, message)


# ── Vectors ──────────────────────────────────────────────────────

def _vector(value: Any, what: str) -> list[float]:
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in value)):
        fail("BAD_PARAM", f"{what} is three finite numbers (x, y, z).")
    return [float(x) for x in value]


def _normalize(vector: list[float], what: str) -> list[float]:
    length = math.sqrt(sum(v * v for v in vector))
    if length < 1e-9:
        fail("BAD_PARAM", f"{what} has no length.")
    return [v / length for v in vector]


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def look_rows(direction: list[float], up: list[float] | None = None) -> list[list[float]]:
    """Rotation rows of a node whose local -Z points along `direction` (lights and cameras)."""
    z = [-x for x in _normalize(direction, "direction")]
    # World Z is the roll reference, with Y at the poles.
    hint = up if up is not None else ([0.0, 1.0, 0.0] if abs(z[2]) > .999 else [0.0, 0.0, 1.0])
    x = _normalize(_cross(hint, z), "up (it is parallel to the direction)")
    return [x, _normalize(_cross(z, x), "up"), z]


def rolled(rows: list[list[float]], degrees: float) -> list[list[float]]:
    """The rows turned about the view axis: a camera rolled clockwise, as whoever holds it sees it."""
    x, y, z = rows
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return [[c * a - s * b for a, b in zip(x, y)], [c * b + s * a for a, b in zip(x, y)], z]


def roll_of(rows: list[list[float]]) -> float | None:
    """The roll `rolled` gave, in degrees; None looking straight up or down, where nothing is upright."""
    z = _normalize(rows[2], "direction")
    if abs(z[2]) > .999:
        return None
    x, y, _ = look_rows([-part for part in z])
    return math.degrees(math.atan2(sum(a * b for a, b in zip(rows[1], x)), sum(a * b for a, b in zip(rows[1], y))))


def sun_travel(elevation: float, azimuth: float) -> list[float]:
    """The direction sunlight travels for a sun `elevation` degrees above the horizon and
    `azimuth` degrees clockwise from +Y (north) toward +X (east)."""
    el, az = math.radians(elevation), math.radians(azimuth)
    return [-math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), -math.sin(el)]


# ── Intensity ────────────────────────────────────────────────────

def _unit(name: Any) -> str:
    if not isinstance(name, str) or not name:
        fail("BAD_PARAM", "unit is a name such as 'lm', 'cd', 'nits', 'W' or 'renderer'.")
    return UNIT_ALIASES.get(name, UNIT_ALIASES.get(name.lower(), name))


def photometric(value: float, source: str, target: str, kind: str, dims: dict[str, float],
                double_sided: bool = False) -> float | None:
    """`value` from one of lm / cd / nits to another for an ideal emitter of this shape."""
    return photo.convert_photometric(value, source, target, kind, dims, double_sided=double_sided)


# ── Parameter values ─────────────────────────────────────────────

def _element(prop: dict[str, Any]) -> str:
    kind = prop["type"]
    return kind[:-2] if kind.endswith("[]") else kind


def _scalar(kind: str, value: Any, where: str, neutral: bool) -> Any:
    if kind == "bool":
        if type(value) is not bool:
            fail("BAD_PARAM", f"{where} takes true or false.")
        return value
    number = isinstance(value, (int, float)) and type(value) is not bool and math.isfinite(value)
    if kind in INTS:
        if not number or int(value) != value:
            fail("BAD_PARAM", f"{where} takes a whole number.")
        return int(value)
    if kind in FLOATS:
        if not number:
            fail("BAD_PARAM", f"{where} takes a number.")
        return math.radians(value) if neutral and kind == "angle" else float(value)
    if kind in ("string", "filename"):
        if not isinstance(value, str):
            fail("BAD_PARAM", f"{where} takes text.")
        return value
    return fail("SCHEMA_CONFLICT", f"{where}: a {kind} parameter has no typed writer.")


def scene_rgb(value: Any) -> Any:
    """'#rrggbb', a screen color, as its scene-linear [r, g, b]; anything else as it is."""
    if not (isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
        return value
    sdk = sys.modules.get("_mx")
    if sdk is not None and hasattr(sdk, "scene_color"):
        return [float(c) for c in sdk.scene_color(value)]  # in the rendering space
    screen = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in screen]


def native_value(prop: dict[str, Any], value: Any, where: str, neutral: bool) -> Any:
    """A value in the form plugin_patch writes into `prop`; neutral angles are degrees."""
    kind = _element(prop)
    if kind in REFS:
        return value
    if prop["type"].endswith("[]") or kind in VECTORS:
        size = VECTORS.get(kind)
        if neutral and size in (3, 4):
            value = scene_rgb(value)
        if size == 4 and isinstance(value, (list, tuple)) and len(value) == 3 and neutral:
            value = list(value) + [1.0]  # an rgb for a color with alpha
        if not isinstance(value, (list, tuple)) or (size is not None and len(value) != size and not prop["type"].endswith("[]")):
            fail("BAD_PARAM", f"{where} takes {'[r, g, b], each 0-1 and linear, or ' if kind in ('color', 'color4') else ''}"
                 + ("'#rrggbb'." if kind in ("color", "color4") else f"{size or 'a list of'} numbers."))
        inner = "float" if kind in VECTORS else kind
        return [_scalar(inner, item, where, neutral) for item in value]
    return _scalar(kind, value, where, neutral)


def neutral_value(prop: dict[str, Any], raw: Any) -> Any:
    if _element(prop) == "angle" and isinstance(raw, (int, float)):
        return math.degrees(raw)
    return raw


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-5 * max(1.0, abs(a), abs(b))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


# ── Context and presets ──────────────────────────────────────────

def context() -> dict[str, Any]:
    return api.native("native:lighting_context", {})


def preset_of(renderer: dict[str, Any] | None) -> dict[str, Any] | None:
    return presets.for_renderer(renderer["class_id"]) if renderer else None


def active_preset(ctx: dict[str, Any]) -> dict[str, Any]:
    renderer = ctx.get("renderer")
    if not renderer:
        fail("UNSUPPORTED", "No production renderer is assigned.")
    preset = preset_of(renderer)
    if preset is None:
        served = sorted(p["id"] for p in presets.all_presets().values() if p["renderers"])
        fail("UNSUPPORTED", f"No renderer preset serves {renderer['label']} (presets: {', '.join(served)}). "
             f"Switch with render_setup(renderer=...), add a preset file to {presets.user_dir()}, or edit "
             "its objects by their own parameters through sdk and plugin_patch.")
    return preset


def recipe_of(preset: dict[str, Any], kind: str) -> dict[str, Any]:
    recipe = preset["recipes"].get(kind)
    if recipe is None:
        fail("UNSUPPORTED", f"{preset['label']} has no '{kind}' in its preset. It offers: "
             f"{', '.join(sorted(preset['recipes']))}.")
    return recipe


def distance_scale(unit: str, ctx: dict[str, Any]) -> float:
    if unit == "scene":
        return 1.0
    if unit not in DISTANCE_UNITS or ctx["meters_per_unit"] <= 0:
        fail("BAD_PARAM", "distance_unit is scene, mm, cm, m, in or ft.")
    return DISTANCE_UNITS[unit] / ctx["meters_per_unit"]


class Schemas:
    """Class schemas (parameter names, types and IDs), read once per call."""

    def __init__(self) -> None:
        self._classes: dict[tuple[int, tuple[int, int]], dict[str, Any]] = {}

    def of(self, spec: dict[str, Any]) -> dict[str, Any]:
        key = (presets.SUPERCLASSES[spec["super"]], tuple(spec["class"]))
        if key not in self._classes:
            self._classes[key] = api.all_properties(class_ref={"superclass_id": key[0], "class_id": list(key[1])})
        return self._classes[key]

    @staticmethod
    def prop(schema: dict[str, Any], name: str) -> dict[str, Any]:
        found = [p for p in schema["properties"] if p["name"] == name]
        # A descriptor repeated identically (FStormSunLight's targeted) is one parameter.
        found = [p for i, p in enumerate(found) if p["property_ref"] not in [q["property_ref"] for q in found[:i]]]
        if len(found) != 1:
            fail("SCHEMA_CONFLICT", f"{schema['identity']['label']} has {len(found)} parameters named {name!r}; "
                 "the preset no longer matches this plugin version.")
        if found[0].get("read_only"):
            fail("SCHEMA_CONFLICT", f"{schema['identity']['label']}.{name} is read-only.")
        return found[0]


# ── Recipes ──────────────────────────────────────────────────────

def recipe_params(recipe: dict[str, Any]) -> dict[str, set[str]]:
    """Every parameter a recipe reads or writes, per object."""
    objects, main = recipe["objects"], presets.main_object(recipe)
    used: dict[str, set[str]] = {name: set() for name in objects}

    def add(name: str) -> None:
        obj, param = presets.split_param(name, objects, main)
        used[obj].add(param)

    for name in list(recipe.get("set") or ()) + list(recipe.get("match") or ()):
        add(name)
    bindings = list((recipe.get("fields") or {}).values()) + list(((recipe.get("intensity") or {}).get("units") or {}).values())
    for raw in bindings:
        binding = presets.binding_of(raw)
        if "param" in binding:
            add(binding["param"])
        for name in binding.get("with") or ():
            add(name)
    exp = recipe.get("exposure")
    if exp:
        for key in ("param", "iso_param", "f_param", "shutter_param"):
            if key in exp:
                add(exp[key])
        for name in exp.get("with") or ():
            add(name)
    wb = recipe.get("white_balance")
    if wb:
        if "param" in wb:
            add(wb["param"])
        for name in wb.get("with") or ():
            add(name)
    return used


def _links(recipe: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """part -> (object, parameter) that holds it, from the recipe's "@part" constants."""
    objects, main = recipe["objects"], presets.main_object(recipe)
    found = {}
    for name, value in (recipe.get("set") or {}).items():
        if isinstance(value, str) and value.startswith("@") and ":" not in value:
            found[value[1:]] = presets.split_param(name, objects, main)
    return found


def _environment_part(recipe: dict[str, Any], part: str, environment: dict[str, Any] | None) -> dict[str, Any] | None:
    """The scene's environment map as this recipe's part, when the recipe binds that part there."""
    if recipe.get("environment") != "@" + part or not environment:
        return None
    same = tuple(environment["class_ref"]["class_id"]) == tuple(recipe["objects"][part]["class"])
    return {"root": "environment"} if same else None


def _field_read(recipe: dict[str, Any], raw_binding: Any, values: dict[str, dict[str, Any]],
                schemas: dict[str, dict[str, Any]]) -> tuple[bool, Any]:
    """(active, neutral value) of one binding on existing objects."""
    binding = presets.binding_of(raw_binding)
    objects, main = recipe["objects"], presets.main_object(recipe)
    if "fixed" in binding:
        return True, binding["fixed"]
    for name, wanted in (binding.get("with") or {}).items():
        obj, param = presets.split_param(name, objects, main)
        if not _same(values.get(obj, {}).get(param), wanted):
            return False, None
    obj, param = presets.split_param(binding["param"], objects, main)
    if param not in values.get(obj, {}):
        return False, None
    raw = values[obj][param]
    index = binding.get("index")
    if index is not None:
        if not isinstance(raw, (list, tuple)) or not raw:
            return False, None
        if index == "all":
            if not all(_same(item, raw[0]) for item in raw):
                return True, None  # the elements differ: no single neutral value
            raw = raw[0]
        elif index < len(raw):
            raw = raw[index]
        else:
            return False, None
    value = neutral_value(Schemas.prop(schemas[obj], param), raw)
    if "values" in binding:
        names = [name for name, number in binding["values"].items() if number == value]
        return True, names[0] if names else None
    if binding.get("invert") and isinstance(value, bool):
        value = not value
    scale = binding.get("scale")
    if scale and isinstance(value, (int, float)) and not isinstance(value, bool):
        value = value / scale
    return True, value


def decode(recipe: dict[str, Any], values: dict[str, dict[str, Any]], schemas: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Neutral fields of existing objects, read through the recipe's bindings."""
    out: dict[str, Any] = {}
    for field, raw in (recipe.get("fields") or {}).items():
        active, value = _field_read(recipe, raw, values, schemas)
        if active and value is not None:
            out[field] = value
    intensity = recipe.get("intensity")
    if intensity:
        ranked = sorted(intensity["units"].items(), key=lambda item: "with" not in presets.binding_of(item[1]))
        for unit, raw in ranked:
            active, value = _field_read(recipe, raw, values, schemas)
            if active and value is not None:
                out["intensity"], out["unit"] = value, unit
                break
    exp = recipe.get("exposure")
    if exp:
        ev = _decode_exposure(recipe, exp, values, schemas)
        if ev is not None:
            out["ev"] = ev
    wb = recipe.get("white_balance")
    if wb and wb.get("mode") == "kelvin" and "param" in wb:
        active, value = _field_read(recipe, wb, values, schemas)
        if active and value is not None:
            out["white_balance"] = value
    return out


def _decode_exposure(recipe: dict[str, Any], exp: dict[str, Any], values: dict[str, dict[str, Any]],
                     schemas: dict[str, dict[str, Any]]) -> float | None:
    """Reference EV100 read back from a camera's native exposure parameters."""
    mode = exp["mode"]
    if mode == "ev":
        active, val = _field_read(recipe, exp, values, schemas)
        if active and isinstance(val, (int, float)):
            return float(val) - float(exp.get("ev_offset", 0.0))
        return None
    if mode == "multiplier":
        active, val = _field_read(recipe, exp, values, schemas)
        if active and isinstance(val, (int, float)) and val > 0.0:
            return float(exp["ev_ref"]) - math.log2(float(val))
        return None
    if mode == "iso_shutter":
        ok_i, iso = _field_read(recipe, {"param": exp["iso_param"]}, values, schemas)
        ok_f, fnum = _field_read(recipe, {"param": exp["f_param"]}, values, schemas)
        ok_s, shut = _field_read(recipe, {"param": exp["shutter_param"]}, values, schemas)
        if ok_i and ok_f and ok_s and iso and fnum and shut and iso > 0 and fnum > 0 and shut > 0:
            t_sec = (1.0 / float(shut)) if exp.get("shutter_is_reciprocal") else float(shut)
            return photo.ev100_from_camera(float(iso), float(fnum), t_sec) - float(exp.get("ev_offset", 0.0))
    return None


def matches(recipe: dict[str, Any], class_id: Any, values: dict[str, Any] | None = None) -> bool:
    """Whether an object of `class_id` (with these main-object values, when known) is this recipe's."""
    main = recipe["objects"][presets.main_object(recipe)]
    if tuple(main["class"]) != tuple(class_id):
        return False
    return values is None or all(_same(values.get(name), wanted) for name, wanted in (recipe.get("match") or {}).items())


# ── The plan ─────────────────────────────────────────────────────

class Plan:
    """A plugin_patch payload under construction; a later write to a parameter replaces an earlier one."""

    def __init__(self, ctx: dict[str, Any]) -> None:
        self.ctx = ctx
        self.creates: list[dict[str, Any]] = []
        self.transforms: list[dict[str, Any]] = []
        self.guards: list[dict[str, Any]] = []
        self.assigns: list[dict[str, Any]] = []
        self.environment: dict[str, Any] | None = None
        self._edits: dict[str, dict[str, Any]] = {}

    def create(self, ident: str, spec: dict[str, Any], schema: dict[str, Any], name: str = "",
               placement: dict[str, Any] | None = None) -> None:
        item = {"id": ident, "class_ref": {"superclass_id": presets.SUPERCLASSES[spec["super"]], "class_id": list(spec["class"])},
                "expected_schema": schema["schema_token"], **(placement or {})}
        if name:
            item["name"] = name
        self.creates.append(item)

    def write(self, owner: Any, prop: dict[str, Any], value: Any, sharing: str = "") -> None:
        """owner: the id of an object created in this plan, or an inspected existing object."""
        if isinstance(owner, str):
            edit = {"owner_ref": {"created": owner}, "property_ref": prop["property_ref"], "value": value}
            key = owner
        else:
            edit = {"owner_ref": owner["owner_ref"], "property_ref": prop["property_ref"], "value": value,
                    "expected_schema": owner["schema_token"], "expected_state": owner["state_token"], "sharing": sharing}
            key = str(owner["owner_ref"].get("handle"))
        self._edits[f"{key}:{prop['property_ref']['block_id']}:{prop['property_ref']['param_id']}"] = edit

    def guard(self, owner: dict[str, Any]) -> None:
        self.guards.append({"owner_ref": owner["owner_ref"], "expected_schema": owner["schema_token"],
                            "expected_state": owner["state_token"]})

    @property
    def empty(self) -> bool:
        return not (self.creates or self._edits or self.transforms or self.assigns or self.environment)

    def payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {"version": 1, "expected_context": self.ctx["context_token"], "creates": self.creates,
                                "edits": list(self._edits.values()), "transforms": self.transforms,
                                "guards": self.guards}
        if self.environment is not None:
            data["environment"] = self.environment
        if self.assigns:
            data["assign"] = self.assigns
        return data


def _inspect(owner_ref: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    data = api.inspect(owner_ref=owner_ref, fields=fields or ["__identity_only__"], limit=256)
    data["values"] = {p["name"]: p.get("value") for p in data["properties"] if p.get("value_status") == "read"}
    return data


def find_node(name: str) -> dict[str, Any] | None:
    """The base object of the node called `name` (identity and owner_ref), or None."""
    try:
        return api.inspect(owner_ref={"node": {"name": name}, "scope": "base_object"}, fields=["__identity_only__"], limit=1)
    except Exception as exc:  # noqa: BLE001 - the bridge reports a missing node as an error payload
        if "NOT_FOUND" in str(exc):
            return None
        raise


def _matrix_read(node: dict[str, Any]) -> list[list[float]]:
    """A node's world matrix rows, read exactly (MAXScript prints six digits by default)."""
    from ...core.maxscript import node_by_name
    from ...server import client

    ref = f"(getAnimByHandle {int(node['handle'])})" if node.get("handle") else node_by_name(node["name"])
    script = (f"(local m = {ref}.transform; local s = \"\"; for r in #(m.row1, m.row2, m.row3, m.row4) do "
              "for v in #(r.x, r.y, r.z) do s += (formattedPrint v format:\".9g\") + \" \"; s)")
    numbers = [float(x) for x in str(client.send_command(script, cmd_type="maxscript").get("result", "")).split()]
    if len(numbers) != 12:
        fail("READ_FAILED", "Could not read the node's transform.")
    return [numbers[i:i + 3] for i in range(0, 12, 3)]


class Item:
    """One thing a call asks for: a recipe and the caller's values, created or updated."""

    def __init__(self, key: str, kind: str, recipe: dict[str, Any], spec: dict[str, Any], name: str) -> None:
        self.key, self.kind, self.recipe, self.spec, self.name = key, kind, recipe, spec, name
        self.main = presets.main_object(recipe)
        self.is_node = recipe["objects"][self.main]["super"] in ("light", "camera")
        self.existing: dict[str, dict[str, Any]] = {}   # object -> inspected state
        self.node: dict[str, Any] | None = None        # {handle, name} once known
        self.notes: list[str] = []
        self.created = False
        self.bound = False  # an existing map bound as the environment, as it is
        self.worn = recipe["objects"][self.main]["super"] == "material"  # a material given to objects
        self.targets: list[dict[str, Any]] = []         # those objects: handle, name, area_m2
        # Parts made only when a field is given (the picture an emitter shows).
        self.left_out = {obj for obj, part in recipe["objects"].items()
                         if part.get("when") and (not isinstance(spec, dict) or spec.get(part["when"]) is None)}

    def ident(self, obj: str) -> str:
        return f"{self.key}.{obj}"

    def owner(self, obj: str) -> Any:
        return self.existing.get(obj) or self.ident(obj)

    def owner_ref(self, obj: str) -> dict[str, Any]:
        return self.existing[obj]["owner_ref"] if obj in self.existing else {"created": self.ident(obj)}


class Compiler:
    def __init__(self, ctx: dict[str, Any], preset: dict[str, Any], unit: str = "scene",
                 call_context: dict[str, Any] | None = None) -> None:
        self.ctx, self.preset = ctx, preset
        self.scale = distance_scale(unit, ctx)
        self.call_context = call_context or {}
        self.schemas = Schemas()
        self.plan = Plan(ctx)
        self.items: list[Item] = []
        self.post_exposure: list[dict[str, Any]] = []
        self._scene_lit: dict[str, Any] | None = None

    # -- existing objects -------------------------------------------------

    def _load_existing(self, item: Item, main_ref: dict[str, Any], extra: dict[str, set[str]]) -> None:
        """Inspect the main object and the parts it links, with every parameter the recipe may touch."""
        used = recipe_params(item.recipe)
        for obj, names in extra.items():
            used[obj] |= names
        item.existing[item.main] = _inspect(main_ref, sorted(used[item.main]))
        links = _links(item.recipe)
        pending = [part for part in item.recipe["objects"] if part != item.main]
        while pending:
            part = pending.pop(0)
            bound = _environment_part(item.recipe, part, self.ctx.get("environment"))
            if bound is not None:  # the part is found where it is bound, not through a link from the main object
                item.existing[part] = _inspect(bound, sorted(used[part]))
                continue
            if item.recipe.get("environment") == "@" + part:
                item.existing[part] = {"missing": True, "values": {}}
                continue
            holder, param = links.get(part, (None, None))
            if holder not in item.existing:
                if holder is None or holder not in item.recipe["objects"]:
                    fail("SCHEMA_CONFLICT", f"The preset does not say where '{part}' is linked.")
                pending.append(part)
                continue
            ref = item.existing[holder]["values"].get(param)
            wanted = tuple(item.recipe["objects"][part]["class"])
            if not isinstance(ref, dict) or tuple(ref.get("class_ref", {}).get("class_id", ())) != wanted:
                item.existing[part] = {"missing": True, "values": {}}
                continue
            item.existing[part] = _inspect(ref, sorted(used[part]))

    def _values(self, item: Item) -> dict[str, dict[str, Any]]:
        return {obj: state.get("values", {}) for obj, state in item.existing.items()}

    def _schemas(self, item: Item) -> dict[str, dict[str, Any]]:
        return {obj: self.schemas.of(spec) for obj, spec in item.recipe["objects"].items()}

    # -- writes -----------------------------------------------------------

    def _collect(self, item: Item, creating: bool) -> tuple[dict[tuple[str, str], tuple[Any, bool]],
                                                            dict[tuple[str, str], dict[Any, Any]]]:
        """(whole-parameter writes, element writes) for an item; each value with whether it is neutral."""
        recipe, spec = item.recipe, item.spec
        objects, fields = recipe["objects"], recipe.get("fields") or {}
        whole: dict[tuple[str, str], tuple[Any, bool]] = {}
        partial: dict[tuple[str, str], dict[Any, Any]] = {}

        def target(name: str) -> tuple[str, str]:
            return presets.split_param(name, objects, item.main)

        if creating:
            for name, value in (recipe.get("set") or {}).items():
                if target(name)[0] in item.left_out:
                    continue
                if isinstance(value, str) and value.startswith("@"):
                    part, _, facet = value[1:].partition(":")
                    if part in item.left_out:
                        continue
                    value = item.owner_ref(part)
                    if facet == "node":  # the scene node of an object created in this plan
                        value = {"created": value["created"] + ":node"}
                whole[target(name)] = (value, False)

        # Expand named light source presets ("led_bulb", "studio_key", "candle", ...).
        preset_name = spec.get("preset")
        if preset_name is not None:
            if not isinstance(preset_name, str) or preset_name.lower() not in photo.LIGHT_PRESETS:
                fail("BAD_PARAM", f"Unknown light preset {preset_name!r}. Presets: {', '.join(sorted(photo.LIGHT_PRESETS))}.")
            lp = photo.LIGHT_PRESETS[preset_name.lower()]
            spec = dict(spec)
            if spec.get("intensity") is None:
                spec["intensity"] = lp["intensity"]
                spec["unit"] = lp["unit"]
            if spec.get("kelvin") is None and spec.get("rgb") is None and ("kelvin" in fields or "rgb" in fields):
                spec["kelvin"] = lp["kelvin"]
            item.spec = spec

        # A recipe may bind a placement word itself (a sun whose elevation is a parameter).
        given = {k: v for k, v in spec.items() if (k not in ENGINE_KEYS or k in fields) and v is not None}
        if "rgb" in given:
            given["rgb"] = scene_rgb(given["rgb"])
        asked, own = given.get("kelvin"), fields.get("kelvin")
        limits = own if isinstance(own, dict) else {}
        beyond = (isinstance(asked, (int, float)) and not isinstance(asked, bool) and 1000 <= asked <= 40000
                  and not limits.get("min", asked) <= asked <= limits.get("max", asked))
        if (own is None or beyond) and "rgb" in fields and given.get("rgb") is None:
            # No Kelvin on this object, or not that far (a PhysicalMaterial starts at 3000): the blackbody
            # colour stands in for it, on an update as well (only a new object takes the recipe's default).
            kelvin = given.pop("kelvin", (recipe.get("defaults") or {}).get("kelvin") if creating else None)
            if kelvin is not None:
                if isinstance(kelvin, bool) or not isinstance(kelvin, (int, float)) or not math.isfinite(kelvin) or kelvin <= 0:
                    fail("BAD_PARAM", "kelvin must be a positive number.")
                given["rgb"] = photo.kelvin_to_linear_rgb(float(kelvin))
                if spec.get("kelvin") is not None:
                    item.notes.append(f"{kelvin:g} K written as its blackbody colour (this object "
                                      + (f"takes {limits.get('min', 0):g} to {limits.get('max', 40000):g} K)" if beyond
                                         else "takes a colour only)"))
        if recipe.get("exposure") and "f_number" not in fields:
            given.pop("f_number", None)  # no aperture to set here: it only enters the EV100 of iso and shutter
        unknown = sorted(set(given) - set(fields))
        if unknown:
            fail("BAD_PARAM", f"{self.preset['label']} '{item.kind}' has no {', '.join(unknown)}. Its fields: "
                 f"{', '.join(sorted(fields)) or 'none'}; plus name, position, aim_at/direction, intensity/unit, native.")
        if "kelvin" in given and "rgb" in given:
            fail("BAD_PARAM", "Give kelvin or rgb, not both.")
        if creating:
            missing = [name for name in recipe.get("requires") or () if name not in given]
            if missing:
                fail("BAD_PARAM", f"A {item.kind} needs {', '.join(missing)}.")
            defaults = dict(recipe.get("defaults") or {})
            if "rgb" in given or "kelvin" not in fields:
                defaults.pop("kelvin", None)
            given = {**defaults, **given}

        def bind(raw: Any, value: Any, label: str, scaled: bool) -> None:
            binding = presets.binding_of(raw)
            if "fixed" in binding:
                if not _same(value, binding["fixed"]):
                    fail("UNSUPPORTED", binding.get("why") or f"{label} can only be {binding['fixed']!r} here.")
                return
            if "values" in binding:
                if value not in binding["values"]:
                    fail("BAD_PARAM", f"{label} is one of {', '.join(binding['values'])}.")
                value = binding["values"][value]
            if "extensions" in binding:
                value = _file(value, binding["extensions"], label)
            number = isinstance(value, (int, float)) and not isinstance(value, bool)
            if number:
                if "min" in binding and value < binding["min"] or "max" in binding and value > binding["max"]:
                    fail("BAD_PARAM", f"{label} must be between {binding.get('min', '-inf')} and {binding.get('max', 'inf')}.")
                if scaled:
                    value = value * self.scale
                value = value * binding.get("scale", 1) if "scale" in binding else value
            if binding.get("invert"):
                if type(value) is not bool:
                    fail("BAD_PARAM", f"{label} takes true or false.")
                value = not value
            for name, wanted in (binding.get("with") or {}).items():
                whole[target(name)] = (wanted, False)
            key = target(binding["param"])
            if "index" in binding:
                partial.setdefault(key, {"count": binding.get("count", 2)})[binding["index"]] = value
            else:
                whole[key] = (value, True)

        for field, value in given.items():
            prop_obj, prop_name = target(presets.binding_of(fields[field]).get("param", ""))
            lengthy = False
            if "param" in presets.binding_of(fields[field]):
                lengthy = _element(Schemas.prop(self.schemas.of(objects[prop_obj]), prop_name)) == "worldUnits"
            bind(fields[field], value, field, lengthy)

        chosen = self._intensity(item, creating, given)
        if chosen is not None:
            value = chosen[1]
            if (recipe.get("intensity") or {}).get("colour_dims") and isinstance(given.get("rgb"), (list, tuple)):
                # The colour multiplies what is emitted: its luminance is taken back out of the number.
                r, g, b = (float(c) for c in given["rgb"][:3])
                luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
                if luminance <= 1e-6:
                    fail("BAD_PARAM", "rgb has no luminance to emit with.")
                value = value / luminance
            bind(chosen[0], value, "intensity", False)

        self._camera_exposure(item, creating, given, bind, whole, target)
        self._camera_white_balance(item, bind)

        for name, value in (spec.get("native") or {}).items():
            whole[target(name)] = (value, False)
        return whole, partial

    def _camera_exposure(self, item: Item, creating: bool, given: dict[str, Any], bind: Any,
                         whole: dict[tuple[str, str], tuple[Any, bool]], target: Any) -> None:
        """Lower unified EV100 / ISO / f_number / shutter camera exposure through recipe['exposure']."""
        exp = item.recipe.get("exposure")
        spec = item.spec
        asked_ev = spec.get("ev") if spec.get("ev") is not None else spec.get("ev100")
        asked_iso = spec.get("iso")
        asked_shut = spec.get("shutter")
        asked_shut_speed = spec.get("shutter_speed")
        asked_comp = spec.get("exposure_comp")
        has_photo_args = any(v is not None for v in (asked_ev, asked_iso, asked_shut, asked_shut_speed, asked_comp))
        if exp is None:
            if has_photo_args:
                fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' has no exposure binding.")
            return
        if not has_photo_args and not creating:
            return
        if not has_photo_args and creating and spec.get("exposure") is not None:
            return  # caller explicitly gave the renderer's raw exposure multiplier

        if asked_ev is not None and any(v is not None for v in (asked_iso, asked_shut, asked_shut_speed)):
            fail("BAD_PARAM", "Give ev (or ev100) OR iso/shutter, not both.")
        if asked_shut is not None and asked_shut_speed is not None:
            fail("BAD_PARAM", "Give shutter (seconds) or shutter_speed (1/s), not both.")
        if asked_ev is not None and spec.get("exposure") is not None:
            fail("BAD_PARAM", "Give ev or exposure, not both.")

        current = self._current(item)

        def positive(value: Any, what: str) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                fail("BAD_PARAM", f"{what} is a positive number.")
            return float(value)

        # The aperture the exposure is computed for: the call's, else the camera's own, else f/8.
        asked_f = given.get("f_number", spec.get("f_number"))
        fnum = positive(asked_f if asked_f is not None else current.get("f_number", 8.0), "f_number")

        ev: float | None = None
        if asked_ev is not None:
            if isinstance(asked_ev, str):
                key = asked_ev.strip().lower()
                if key == "auto":
                    ev, reason = self._auto_ev(item)
                    item.notes.append(reason)
                elif key in photo.EXPOSURE_PRESETS:
                    ev = float(photo.EXPOSURE_PRESETS[key]["ev"])
                    item.notes.append(f"exposure preset '{key}' -> EV100 {ev:g} ({photo.EXPOSURE_PRESETS[key]['label']})")
                else:
                    fail("BAD_PARAM", f"Unknown ev preset {asked_ev!r}. Use a number, 'auto', or one of: "
                         f"{', '.join(sorted(photo.EXPOSURE_PRESETS))}.")
            elif isinstance(asked_ev, (int, float)) and not isinstance(asked_ev, bool) and math.isfinite(asked_ev):
                ev = float(asked_ev)
            else:
                fail("BAD_PARAM", "ev must be a finite number, 'auto', or a preset name.")
        elif any(v is not None for v in (asked_iso, asked_shut, asked_shut_speed)):
            iso = positive(asked_iso, "iso") if asked_iso is not None else 100.0
            if asked_shut is not None:
                t_sec = positive(asked_shut, "shutter (seconds)")
            elif asked_shut_speed is not None:
                t_sec = 1.0 / positive(asked_shut_speed, "shutter_speed (125 for 1/125 s)")
            else:
                t_sec = 1.0 / 125.0
            ev = photo.ev100_from_camera(iso, fnum, t_sec)
        elif creating:
            ev, reason = self._auto_ev(item)
            item.notes.append(reason)
        elif asked_comp is not None:
            # exposure_comp alone moves the exposure the camera has now.
            ev = current.get("ev")
            if ev is None:
                fail("BAD_PARAM", f"'{item.name}' has no EV100 to compensate (its exposure is not in the mode this "
                     "preset writes). Give ev with exposure_comp.")
            if isinstance(asked_comp, (int, float)) and not isinstance(asked_comp, bool):
                item.notes.append(f"exposure_comp {float(asked_comp):+g} applied to the camera's EV100 {ev:g}")

        if ev is None:
            return
        if asked_comp is not None:
            if isinstance(asked_comp, bool) or not isinstance(asked_comp, (int, float)) or not math.isfinite(asked_comp):
                fail("BAD_PARAM", "exposure_comp is a number of stops.")
            ev = ev - float(asked_comp)  # positive compensation brightens -> lower EV100

        mode = exp["mode"]
        if mode == "ev":
            native_ev = ev + float(exp.get("ev_offset", 0.0))
            lo = exp.get("min")
            hi = exp.get("max")
            if lo is not None and native_ev < lo:
                native_ev = float(lo)
                item.notes.append(f"camera EV clamped to renderer minimum {lo:g}")
            elif hi is not None and native_ev > hi:
                native_ev = float(hi)
                item.notes.append(f"camera EV clamped to renderer maximum {hi:g}")
            bind({k: exp[k] for k in ("param", "with") if k in exp}, native_ev, "ev", False)
        elif mode == "multiplier":
            mult = 2.0 ** (float(exp["ev_ref"]) - ev)
            lo = exp.get("min")
            hi = exp.get("max")
            if lo is not None and mult < lo:
                mult = float(lo)
                item.notes.append(f"camera exposure multiplier clamped to renderer minimum {lo:g}")
            elif hi is not None and mult > hi:
                mult = float(hi)
                item.notes.append(f"camera exposure multiplier clamped to renderer maximum {hi:g}")
            bind({k: exp[k] for k in ("param", "with") if k in exp}, mult, "ev", False)
        elif mode == "iso_shutter":
            native_ev = ev + float(exp.get("ev_offset", 0.0))
            iso = positive(asked_iso, "iso") if asked_iso is not None else 100.0
            t_sec = photo.shutter_from_ev100(native_ev, iso, fnum)
            shut_val = (1.0 / t_sec) if exp.get("shutter_is_reciprocal") else t_sec
            lo, hi = float(exp.get("shutter_min", 0.001)), float(exp.get("shutter_max", 99999.0))
            if not lo <= shut_val <= hi:
                # The shutter cannot reach this exposure: it stops at its limit and the ISO carries the rest.
                shut_val = min(max(shut_val, lo), hi)
                t_sec = (1.0 / shut_val) if exp.get("shutter_is_reciprocal") else shut_val
                iso = 100.0 * fnum * fnum / (t_sec * 2.0 ** native_ev)
                item.notes.append(f"shutter held at its limit; ISO {iso:.4g} carries EV100 {ev:g}"
                                  + (f" (not the iso {asked_iso:g} asked)" if asked_iso is not None else ""))
            whole[target(exp["iso_param"])] = (iso, True)
            whole[target(exp["f_param"])] = (fnum, True)
            whole[target(exp["shutter_param"])] = (shut_val, True)

        if exp.get("exposure_control"):
            self.post_exposure.append({"kind": exp["exposure_control"], "ev": ev, "preset": self.preset["id"]})

    def _camera_white_balance(self, item: Item, bind: Any) -> None:
        wb_val = item.spec.get("white_balance")
        if wb_val is None:
            return
        rule = item.recipe.get("white_balance")
        if rule is None:
            fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' has no white_balance binding.")
        if isinstance(wb_val, bool) or not isinstance(wb_val, (int, float)) or not math.isfinite(wb_val):
            fail("BAD_PARAM", "white_balance is a colour temperature in Kelvin (e.g. 5600 or 6500).")
        kelvin = float(wb_val)
        if "min" in rule and kelvin < rule["min"] or "max" in rule and kelvin > rule["max"]:
            fail("BAD_PARAM", f"white_balance must be between {rule.get('min', 1000)} and {rule.get('max', 25000)} K.")
        if rule.get("param"):
            if rule["mode"] == "rgb":
                rgb = photo.kelvin_to_linear_rgb(kelvin)
                bind({"param": rule["param"]}, rgb, "white_balance", False)
            else:
                bind({k: rule[k] for k in ("param", "with") if k in rule}, kelvin, "white_balance", False)
        if rule.get("exposure_control"):
            self.post_exposure.append({"kind": rule["exposure_control"], "wb": kelvin, "preset": self.preset["id"]})

    def _auto_ev(self, item: Item) -> tuple[float, str]:
        """An EV100 for the lighting this call describes together with what the scene already has."""
        aim = item.spec.get("aim_at")
        subject_m = None
        if isinstance(aim, (list, tuple)) and len(aim) == 3:
            factor = self.scale * self.ctx.get("meters_per_unit", 0.01)
            subject_m = [float(c) * factor for c in aim]
        call = self.call_context
        sun, lights, environment = call.get("sun"), list(call.get("lights") or []), call.get("environment")
        asked_environment = environment is not None
        if isinstance(environment, dict) and ((environment.get("kind") or "hdri") != "hdri"
                                              or environment.get("enabled") is False):
            environment = None  # a black or switched-off environment lights nothing
        scene = self._scene_lighting()
        scene_sun = scene["sun"] is not None and (
            sun is None or not any(sun.get(k) is not None for k in ("elevation", "direction", "position")))
        if scene_sun:  # the sun the scene has, with whatever this call changes on it
            sun = {**scene["sun"], **(sun or {})}
        named = {spec.get("name") for spec in lights if isinstance(spec, dict)}
        scene_lights = [spec for spec in scene["lights"] if spec.get("name") not in named]
        if not asked_environment:
            environment = scene["environment"]
        ev, reason = photo.suggest_ev100(
            sun=sun,
            lights=lights + scene_lights,
            environment=environment,
            subject_m=subject_m,
            meters_per_unit=self.ctx.get("meters_per_unit", 0.01),
            distance_scale=self.scale,
        )
        if scene_sun and " for sun " in reason:
            reason += ", the sun already in the scene"
        elif scene_lights and " light(s) " in reason:
            reason += ", the scene's own lights included"
        return ev, reason

    def _scene_lighting(self) -> dict[str, Any]:
        """The sun, lights and HDRI the scene already has, as a call would describe them.

        Only what auto exposure can weigh: lengths in the call's distance unit, and intensities in
        a photometric unit (a renderer's own number goes back through the recipe's calibration).
        It is advice for an exposure, so a scene it cannot read counts as an unlit one.
        """
        if self._scene_lit is not None:
            return self._scene_lit
        found: dict[str, Any] = {"sun": None, "lights": [], "environment": None}
        self._scene_lit = found
        try:
            env = self.ctx.get("environment")
            for node in [n for n in scene_nodes() if n["super"] == "light"][:MAX_LISTED]:
                entry = recognize(self.preset, node, self.schemas, env)
                kind = entry.get("kind")
                if not kind or entry.get("enabled") is False:
                    continue
                if kind in ("sun", "solar_sun"):
                    if found["sun"] is None:
                        found["sun"] = {k: entry[k] for k in ("elevation", "intensity") if entry.get(k) is not None}
                    continue
                value, unit = entry.get("intensity"), entry.get("unit")
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if unit not in PHOTOMETRIC:
                    calibrated = (self.preset["recipes"][kind].get("intensity") or {}).get("calibrated") or {}
                    back = next(((p, c["factor"]) for p, c in calibrated.items()
                                 if p in PHOTOMETRIC and c["unit"] == unit and c["factor"] > 0), None)
                    if back is None:
                        continue
                    value, unit = value / back[1], back[0]
                spec: dict[str, Any] = {"name": entry.get("name"), "kind": kind, "intensity": value, "unit": unit,
                                        "double_sided": bool(entry.get("double_sided", False))}
                for key in ("width", "height", "radius", "length"):
                    if isinstance(entry.get(key), (int, float)) and not isinstance(entry.get(key), bool):
                        spec[key] = entry[key] / self.scale
                if isinstance(entry.get("position"), (list, tuple)) and len(entry["position"]) == 3:
                    spec["position"] = [c / self.scale for c in entry["position"]]
                found["lights"].append(spec)
            if env and self.ctx.get("environment_enabled") is not False:
                recipe = self.preset["recipes"].get("hdri")
                if (recipe and (recipe.get("environment") or "")[1:] == presets.main_object(recipe)
                        and matches(recipe, env["class_ref"]["class_id"])):
                    _, main_values = read_objects(recipe, {"root": "environment"}, self.schemas)
                    if matches(recipe, env["class_ref"]["class_id"], main_values):
                        found["environment"] = {"kind": "hdri"}
        except Exception:  # noqa: BLE001 - see the docstring: what was read so far still counts
            pass
        return found

    def _intensity(self, item: Item, creating: bool, given: dict[str, Any]) -> tuple[Any, float] | None:
        """(unit binding, native value) for the item's intensity, or None when nothing is to be written."""
        rule, spec = item.recipe.get("intensity"), item.spec
        asked = spec.get("intensity")
        if rule is None:
            if asked is not None:
                fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' has no intensity.")
            return None
        units, default = rule["units"], rule.get("default")
        calibrated = rule.get("calibrated") or {}
        if asked is None:
            if spec.get("unit") is not None:
                fail("BAD_PARAM", "unit needs an intensity.")
            if not (creating and default):
                return None
            candidates = [(default["value"], _unit(default["unit"]))]
        elif isinstance(asked, dict):
            # {"lm": 800, "fstorm": 30}: the first unit or preset id this renderer can take. Its own
            # id is the renderer's own number: the default's unit where the renderer takes that
            # unit itself (V-Ray's lm), else what 'renderer' stands for, never a converted unit.
            own = default["unit"] if default and default["unit"] in units else "renderer"
            candidates = [(value, own if key == self.preset["id"] else _unit(key)) for key, value in asked.items()]
        else:
            candidates = [(asked, _unit(spec["unit"]) if spec.get("unit") is not None else (default or {}).get("unit"))]
        dims = self._dims_m(item, given)
        if "areas_differ" in dims and any(unit == "lm" for _, unit in candidates):
            fail("BAD_PARAM", "These objects differ in surface area, so one material cannot give each the same "
                 "lumens. Give the luminance in nits, or one emitter per size.")
        double_sided = bool(given.get("double_sided", self._current(item).get("double_sided", False)))
        for value, unit in candidates:
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                fail("BAD_PARAM", "intensity is a number of zero or more.")
            if unit == "renderer" and "renderer" not in units:
                # 'renderer' always means the renderer's own number: its watts, else the default's
                # unit when the renderer takes that one itself, else the one unit it takes (cd).
                if "W" in units:
                    unit = "W"
                elif default and default["unit"] in units:
                    unit = default["unit"]
                elif len(units) == 1:
                    unit = next(iter(units))
            if unit in units:
                return units[unit], value
            for native in units:
                if unit in PHOTOMETRIC and native in PHOTOMETRIC:
                    converted = photometric(value, unit, native, item.kind, dims, double_sided=double_sided)
                    if converted is not None:
                        if asked is not None:
                            shape = "over its surface area" if item.worn else f"ideal {item.kind} emitter"
                            item.notes.append(f"intensity {value:g} {unit} written as {converted:.6g} {native} ({shape})")
                        return units[native], converted
            if unit in calibrated:
                cal = calibrated[unit]
                native_val = value * cal["factor"]
                if asked is not None:
                    item.notes.append(f"intensity {value:g} {unit} calibrated to {native_val:.6g} {cal['unit']}")
                return units[cal["unit"]], native_val
            for cal_unit, cal in calibrated.items():
                if unit in PHOTOMETRIC and cal_unit in PHOTOMETRIC:
                    mid = photometric(value, unit, cal_unit, item.kind, dims, double_sided=double_sided)
                    if mid is not None:
                        native_val = mid * cal["factor"]
                        if asked is not None:
                            item.notes.append(f"intensity {value:g} {unit} ({mid:.6g} {cal_unit}) calibrated to "
                                              f"{native_val:.6g} {cal['unit']}")
                        return units[cal["unit"]], native_val
            approx = (rule.get("approx") or {}).get(unit)
            if approx:
                item.notes.append(f"intensity {value:g} {unit} written as {value * approx['factor']:.6g} "
                                  f"{approx['unit']}, approximately: {approx['basis']}")
                return units[approx["unit"]], value * approx["factor"]
        offered = set(units) | set(calibrated) | set(rule.get("approx") or {})
        if (set(units) | set(calibrated)) & set(PHOTOMETRIC):
            offered |= {"lm", "nits"} if item.worn else {"lm", "cd"} | (set() if item.kind == "point" else {"nits"})
        asked_units = ", ".join(str(unit) for _, unit in candidates)
        return fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' takes intensity in {', '.join(sorted(offered))}, "
                    f"not {asked_units}. Use one of those, or intensity={{'lm': ..., '{self.preset['id']}': ...}} "
                    "to give this renderer its own number.")

    def _current(self, item: Item) -> dict[str, Any]:
        """The neutral fields an existing item has now; nothing for one being created."""
        return decode(item.recipe, self._values(item), self._schemas(item)) if item.existing else {}

    def _dims_m(self, item: Item, given: dict[str, Any]) -> dict[str, float]:
        """The emitter's size in meters, from the call or the existing light."""
        if item.worn:  # a surface: what it emits in lumens is its luminance over its area
            areas = [target["area_m2"] for target in item.targets]
            if not areas or min(areas) <= 0:
                return {}
            if max(areas) > 1.02 * min(areas):
                return {"areas_differ": 1.0}
            return {"area": sum(areas) / len(areas)}
        current = self._current(item)
        meters = self.ctx["meters_per_unit"]
        dims = {}
        for name in ("width", "height", "radius", "length"):
            if isinstance(given.get(name), (int, float)):
                dims[name] = given[name] * self.scale * meters
            elif isinstance(current.get(name), (int, float)):
                dims[name] = current[name] * meters
        return dims

    def _emit(self, item: Item, creating: bool) -> None:
        whole, partial = self._collect(item, creating)
        values = self._values(item)
        sharing = item.spec.get("sharing") or ""
        if sharing not in ("", "all_instances"):
            fail("BAD_PARAM", "sharing is omitted or 'all_instances'.")
        for (obj, param), elements in partial.items():
            prop = Schemas.prop(self.schemas.of(item.recipe["objects"][obj]), param)
            size = VECTORS.get(_element(prop)) or elements.pop("count")
            elements.pop("count", None)
            current = values.get(obj, {}).get(param)
            vector = list(current) if isinstance(current, (list, tuple)) and len(current) == size else [0.0] * size
            for index, value in elements.items():
                for i in (range(size) if index == "all" else [index]):
                    if i >= size:
                        fail("SCHEMA_CONFLICT", f"{param} has {size} elements; the preset writes element {i}.")
                    vector[i] = value
            whole[(obj, param)] = (vector, True)
        for (obj, param), (value, neutral) in whole.items():
            if item.existing.get(obj, {}).get("missing"):
                fail("UNSUPPORTED", f"'{item.name}' links a different {obj} than this preset builds; edit that "
                     "object by its own parameters.")
            prop = Schemas.prop(self.schemas.of(item.recipe["objects"][obj]), param)
            raw = native_value(prop, value, f"{item.kind}.{param}", neutral)
            if obj in item.existing and param in values.get(obj, {}) and _same(values[obj][param], raw):
                continue  # already so: nothing to write, and nothing to trip a controller guard
            self.plan.write(item.owner(obj), prop, raw, sharing)

    # -- placement --------------------------------------------------------

    def _direction(self, spec: dict[str, Any], position: list[float] | None,
                   current: list[float] | None = None) -> list[float] | None:
        """The direction the call asks for. `current` is the direction an existing node has,
        so an elevation or an azimuth given alone keeps the other."""
        angles = spec.get("elevation") is not None or spec.get("azimuth") is not None
        given = [k for k in ("direction", "aim_at") if spec.get(k) is not None] + (["elevation/azimuth"] if angles else [])
        if len(given) > 1:
            fail("BAD_PARAM", "Give one of direction, aim_at, or elevation with azimuth.")
        if spec.get("direction") is not None:
            return _normalize(_vector(spec["direction"], "direction"), "direction")
        if spec.get("aim_at") is not None:
            if position is None:
                fail("BAD_PARAM", "aim_at needs a position.")
            target = [x * self.scale for x in _vector(spec["aim_at"], "aim_at")]
            return _normalize([target[i] - position[i] for i in range(3)], "aim_at (it is the position)")
        if angles:
            elevation, azimuth = spec.get("elevation"), spec.get("azimuth")
            for value in (elevation, azimuth):
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                    fail("BAD_PARAM", "elevation and azimuth are degrees.")
            if current is not None:  # where the light stands now, seen from where it shines
                if elevation is None:
                    elevation = math.degrees(math.asin(max(-1.0, min(1.0, -current[2]))))
                if azimuth is None:
                    azimuth = math.degrees(math.atan2(-current[0], -current[1])) % 360
            if elevation is None:
                fail("BAD_PARAM", "azimuth needs an elevation.")
            return sun_travel(float(elevation), float(180.0 if azimuth is None else azimuth))
        return None

    def _place(self, item: Item, creating: bool) -> dict[str, Any] | None:
        """Where the call puts the item: {"matrix": rows} or {"position": point}; None keeps it where it is.

        A position alone is used where the rotation is not the node's to set: a light aimed
        by where it stands, or one the renderer keeps on a look-at controller.
        """
        recipe, spec = item.recipe, item.spec
        aim = recipe.get("aim", "none")
        position = [x * self.scale for x in _vector(spec["position"], "position")] if spec.get("position") is not None else None
        bound = recipe.get("fields") or {}  # placement words the recipe stores as parameters are not an aim
        aimed = any(spec.get(k) is not None and k not in bound for k in ("direction", "aim_at", "elevation", "azimuth"))
        up = _normalize(_vector(spec["up"], "up"), "up") if spec.get("up") is not None else None
        roll = spec.get("roll")
        if roll is not None:
            if isinstance(roll, bool) or not isinstance(roll, (int, float)) or not math.isfinite(roll):
                fail("BAD_PARAM", "roll is degrees: positive turns a camera clockwise.")
            if up is not None:
                fail("BAD_PARAM", "Give up or roll, not both.")
            if aim != "-z" or not item.is_node:
                fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' has no roll.")
        if not item.is_node:
            if position is not None or aimed:
                fail("BAD_PARAM", f"{self.preset['label']} '{item.kind}' is not a scene object; it has no position or direction.")
            return None
        if aim == "none":
            if aimed:
                fail("UNSUPPORTED", f"{self.preset['label']} '{item.kind}' is not placed by direction. Its fields: "
                     f"{', '.join(sorted(recipe.get('fields') or {}))}.")
            if position is None and not creating:
                return None
            return {"position": position or [0.0, 0.0, 0.0]}
        if aim == "from_position":
            # The light shines at the world origin from where it stands.
            standing = None if creating or not aimed else _matrix_read(item.node)[3]
            now = _normalize([-x for x in standing], "position") if standing and any(standing) else None
            travel = self._direction(spec, position, now) if aimed else None
            if travel is None and position is not None:
                travel = _normalize([-x for x in position], "position (it is the world origin)")
            if travel is None:
                if creating:
                    fail("BAD_PARAM", f"A {item.kind} needs elevation and azimuth, or a direction.")
                return None
            if position is None:
                distance = float(recipe.get("distance_m", 10)) / self.ctx["meters_per_unit"]
                position = [-x * distance for x in travel]
            return {"position": position}
        held = None if creating or not (aimed or roll is not None) else _matrix_read(item.node)
        direction = self._direction(spec, position if position is not None else (held[3] if held else None),
                                    [-x for x in held[2]] if held else None)
        if creating:
            if direction is None and recipe.get("oriented"):
                fail("BAD_PARAM", f"A {item.kind} needs aim_at or direction" +
                     (" (or elevation and azimuth)." if item.kind in ("sun", "moon") else "."))
            rows = look_rows(direction, up) if direction else IDENTITY
            return {"matrix": (rolled(rows, roll) if roll else rows) + [position or [0.0, 0.0, 0.0]]}
        if direction is None and roll is not None:
            direction = [-x for x in held[2]]
        elif held is not None and roll is None and up is None and item.kind == "camera":
            roll = roll_of(held)  # aimed elsewhere, a camera keeps the roll it had
        if direction is None and position is None:
            return None
        if direction is None:
            return {"position": position}
        current = held or _matrix_read(item.node)
        rows = look_rows(direction, up)
        return {"matrix": (rolled(rows, roll) if roll else rows) + [position or current[3]]}

    # -- items ------------------------------------------------------------

    def _kind_of(self, spec: dict[str, Any]) -> str:
        """The kind of the light `spec` names: an edit of one that exists need not repeat it."""
        name = spec.get("name")
        found = find_node(name) if isinstance(name, str) and name else None
        if found is None:
            fail("BAD_PARAM", "Each new light needs a kind, e.g. {'kind': 'sphere', 'radius': 5, ...}"
                 + (f"; there is no '{name}' yet." if name else "."))
        class_id = found["identity"]["class_id"]
        kinds = {kind: recipe for kind, recipe in self.preset["recipes"].items()
                 if recipe["objects"][presets.main_object(recipe)]["super"] == "light" and matches(recipe, class_id)}
        if len(kinds) > 1:  # one class serves several kinds, told apart by its parameters
            params = sorted({param for recipe in kinds.values() for param in recipe.get("match") or {}})
            values = _inspect(found["owner_ref"], params)["values"]
            kinds = {kind: recipe for kind, recipe in kinds.items() if matches(recipe, class_id, values)}
        if not kinds:
            fail("KIND_MISMATCH", f"'{name}' exists and is a {found['identity']['label']}, not a light of "
                 f"{self.preset['label']}. Delete it or use another name.")
        return next(iter(kinds))

    def add(self, kind: str, spec: dict[str, Any], index: int) -> Item:
        if not isinstance(spec, dict):
            fail("BAD_PARAM", f"A {kind} is described by a dict of fields.")
        kind = kind or self._kind_of(spec)
        recipe = recipe_of(self.preset, kind)
        name = spec.get("name") or DEFAULT_NAMES.get(kind) or f"{kind.capitalize()}_{index + 1:02d}"
        if not isinstance(name, str):
            fail("BAD_PARAM", "name is text.")
        item = Item(f"i{len(self.items)}", kind, recipe, spec, name)
        if spec.get("map") is not None:
            return self._bind_map(item)
        native = spec.get("native") or {}
        if not isinstance(native, dict):
            fail("BAD_PARAM", "native is a dict of the renderer's own parameter names and values.")
        extra: dict[str, set[str]] = {obj: set() for obj in recipe["objects"]}
        for param in native:
            obj, plain = presets.split_param(param, recipe["objects"], item.main)
            extra[obj].add(plain)
        if item.worn:
            item.targets = self._targets(item)
        # The black environment stands for no environment: anything asked for takes its place.
        replace = bool(spec.get("replace")) or (kind != "none" and bool(recipe.get("environment"))
                                                and self._dark_environment())

        if item.is_node:
            found = find_node(name)
            if not spec.get("name"):
                name, found = self._own_default(item, name, found)
            if found is not None:
                identity = found["identity"]
                if not matches(recipe, identity["class_id"]):
                    fail("KIND_MISMATCH", f"'{name}' exists and is a {identity['label']}, not this renderer's "
                         f"{kind}. Delete it or use another name.")
                self._load_existing(item, found["owner_ref"], extra)
                if not matches(recipe, identity["class_id"], item.existing[item.main]["values"]):
                    fail("KIND_MISMATCH", f"'{name}' exists as another kind of {identity['label']}; a light's kind "
                         "is not changed by an edit. Delete it or use another name.")
                item.node = {"name": name}  # one node carries this name, or find_node had refused
        elif recipe.get("environment"):
            env_obj = recipe["environment"][1:]
            current = self.ctx.get("environment")
            if current and not replace:
                same = tuple(current["class_ref"]["class_id"]) == tuple(recipe["objects"][env_obj]["class"])
                if same and env_obj == item.main:
                    self._load_existing(item, {"root": "environment"}, extra)
                    # One class serves several kinds (Octane's environment is its image and its black one).
                    same = matches(recipe, current["class_ref"]["class_id"], item.existing[item.main]["values"])
                if not same or env_obj != item.main:
                    fail("ENVIRONMENT_EXISTS", "The scene already has another environment map. Pass replace=True in "
                         "environment to replace it; the old map stays in the scene's materials.")
            if kind == "none":
                dome = self.preset["recipes"].get("hdri")
                lit = find_node(DEFAULT_NAMES["hdri"]) if dome and not dome.get("environment") else None
                if lit is not None and matches(dome, lit["identity"]["class_id"]):
                    item.notes.append(f"The dome light '{DEFAULT_NAMES['hdri']}' still lights the scene; switch it off "
                                      "with environment={'enabled': False} or delete it.")

        creating = item.main not in item.existing
        item.created = creating
        if creating and recipe.get("environment") and self.ctx.get("environment") and not replace:
            fail("ENVIRONMENT_EXISTS", f"A {kind} brings its own environment map and the scene already has one. Pass "
                 "replace=True to replace it; the old map stays in the scene's materials.")
        for guard in recipe.get("guards") or ():
            self._guard(guard)
        placement = self._place(item, creating) if (item.is_node or creating) else None
        if creating:
            for obj, obj_spec in recipe["objects"].items():
                if obj in item.left_out:
                    continue
                main = obj == item.main
                self.plan.create(item.ident(obj), obj_spec, self.schemas.of(obj_spec),
                                 name if main and (item.is_node or item.worn) else "",
                                 placement if main and item.is_node else None)
            for target in item.targets:
                self.plan.assigns.append({"node": {"handle": target["handle"]},
                                          "material": {"created": item.ident(item.main)}})
            env = recipe.get("environment")
            if env:
                if self.plan.environment is not None:
                    fail("BAD_PARAM", "One environment per call.")
                self.plan.environment = {"owner_ref": {"created": item.ident(env[1:])}, "replace_existing": replace}
        elif placement is not None:
            self.plan.transforms.append({"node": {"name": item.node["name"]}, **placement})
        self._emit(item, creating)
        self.items.append(item)
        return item

    def _targets(self, item: Item) -> list[dict[str, Any]]:
        """The objects an emitter is worn by: handle, name and surface area in square meters.

        `objects` is a name or a list of names; * and ? match several (Globe_*).
        """
        from ...core.maxscript import safe_string
        from ...server import client

        asked = item.spec.get("objects")
        patterns = [asked] if isinstance(asked, str) else list(asked or [])
        if not patterns or not all(isinstance(p, str) and p for p in patterns):
            fail("BAD_PARAM", f"An {item.kind} needs objects: the name (or names, or a pattern such as 'Globe_*') "
                 "of the objects that emit.")
        tests = " or ".join(f'(matchPattern o.name pattern:"{safe_string(p)}")' for p in patterns)
        script = ('(local s = stringstream ""; for o in objects where (' + tests + ') do (local a = -1.0; '
                  "if superclassof o == GeometryClass do (local m = snapshotAsMesh o; a = 0.0; "
                  "for f = 1 to m.numfaces do a += meshop.getFaceArea m f; delete m); "
                  'format "%|%|%\n" (getHandleByAnim o) (formattedPrint a format:".9g") o.name to:s); s as string)')
        text = str(client.send_command(script, cmd_type="maxscript").get("result", ""))
        meters = self.ctx["meters_per_unit"]
        found = []
        for line in text.splitlines():
            parts = line.split("|", 2)
            if len(parts) != 3:
                continue
            area = float(parts[1])
            if area < 0:
                fail("BAD_PARAM", f"'{parts[2]}' is not geometry; only a surface can emit.")
            found.append({"handle": int(re.sub(r"\D", "", parts[0]) or 0), "name": parts[2], "area_m2": area * meters * meters})
        missing = [p for p in patterns if not any(_matches_name(p, t["name"]) for t in found)]
        if missing:
            fail("NOT_FOUND", f"No object is named {', '.join(repr(p) for p in missing)}.")
        if len(found) > 256:
            fail("BAD_PARAM", f"{len(found)} objects match; an emitter is worn by 256 at most.")
        return found

    def _dark_environment(self) -> bool:
        """Whether the scene's environment is this preset's black one ('none')."""
        current, dark = self.ctx.get("environment"), self.preset["recipes"].get("none")
        if not current or not dark or not matches(dark, current["class_ref"]["class_id"]):
            return False
        wanted = sorted(dark.get("match") or ())
        return matches(dark, current["class_ref"]["class_id"], _inspect({"root": "environment"}, wanted)["values"])

    def _own_default(self, item: Item, name: str, found: dict[str, Any] | None) -> tuple[str, dict[str, Any] | None]:
        """The node a defaulted name stands for on this renderer: (name, the node or None).

        Every preset calls its sun "Sun", so after a renderer switch that name belongs to
        the other renderer's object. It is left alone, and this renderer's own lives beside
        it as "Sun_<preset>": found there on later calls too, also once the other is gone.
        A name the caller gave is never replaced; a mismatch there is refused.
        """
        if found is not None and matches(item.recipe, found["identity"]["class_id"]):
            return name, found
        own = f"{name}_{self.preset['id']}"
        own_found = find_node(own)
        if found is None and own_found is None:
            return name, None
        if own_found is None:
            item.notes.append(f"'{name}' is a {found['identity']['label']}, which this renderer does not use; it was "
                              f"left as it is and this renderer's {item.kind} is '{own}'.")
        item.name = own
        return own, own_found

    def _bind_map(self, item: Item) -> Item:
        """Bind a texture map that already exists (a procedural sky, an inspected map) as the
        scene environment, as it is: its own settings are edited by its own parameters."""
        recipe, spec = item.recipe, item.spec
        if not recipe.get("environment"):
            fail("UNSUPPORTED", f"{self.preset['label']} lights the scene from a dome light, which this command "
                 "builds from a path; it does not bind an existing map.")
        extra = sorted(k for k, v in spec.items() if v is not None and k not in ("map", "replace", "kind", "name"))
        if extra or not isinstance(spec["map"], dict):
            fail("BAD_PARAM", "map is the owner_ref of an inspected texture map and is bound as it is" +
                 (f"; {', '.join(extra)} belong to the map's own parameters." if extra else "."))
        if self.ctx.get("environment") and not spec.get("replace"):
            fail("ENVIRONMENT_EXISTS", "The scene already has an environment map. Pass replace=True in environment "
                 "to replace it; the old map stays in the scene's materials.")
        for guard in recipe.get("guards") or ():
            self._guard(guard)
        if self.plan.environment is not None:
            fail("BAD_PARAM", "One environment per call.")
        self.plan.environment = {"owner_ref": spec["map"], "replace_existing": bool(spec.get("replace"))}
        item.bound = True
        self.items.append(item)
        return item

    def _guard(self, guard: dict[str, Any]) -> None:
        """A renderer setting the recipe depends on: checked now, and locked into the transaction."""
        state = _inspect({"root": "renderer"}, [guard["param"]])
        found = [p for p in state["properties"] if p["name"] == guard["param"]]
        pinned = "id" not in guard or (len(found) == 1 and found[0]["property_ref"].get("param_id") == guard["id"]
                                       and found[0]["property_ref"].get("block_id") == guard.get("block", 0))
        if (not pinned or guard["param"] not in state["values"]
                or not _same(state["values"][guard["param"]], guard["equals"])):
            fail("UNSUPPORTED", guard.get("message") or f"The renderer's {guard['param']} must be {guard['equals']!r}.")
        self.plan.guard(state)

    def settings(self, values: dict[str, Any]) -> list[str]:
        """Queue renderer settings (neutral names, or the renderer's own); returns the names written."""
        if not values:
            return []
        bound = self.preset.get("settings") or {}
        wanted: dict[str, tuple[Any, bool, Any]] = {}
        for name, value in values.items():
            binding = presets.binding_of(bound[name]) if name in bound else {"param": name}
            if "chain" in binding:
                self._switch(name, binding, value)
                continue
            if "values" in binding:
                if value not in binding["values"]:
                    fail("BAD_PARAM", f"{name} is one of {', '.join(binding['values'])}.")
                value = binding["values"][value]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if "min" in binding and value < binding["min"] or "max" in binding and value > binding["max"]:
                    fail("BAD_PARAM", f"{name} must be between {binding.get('min', '-inf')} and {binding.get('max', 'inf')}.")
                value = value * binding.get("scale", 1) if "scale" in binding else value
            if binding.get("invert") and type(value) is bool:
                value = not value
            for other, fixed in (binding.get("with") or {}).items():
                wanted.setdefault(other, (fixed, False, name))
            wanted[binding["param"]] = (value, name in bound, name)
        if not wanted:
            return sorted(values)
        state = _inspect({"root": "renderer"}, sorted(wanted))
        known = {p["name"]: p for p in state["properties"]}
        for param, (value, neutral, asked) in wanted.items():
            if param not in known:
                offered = ", ".join(sorted(bound)) or "none"
                fail("BAD_PARAM", f"{self.preset['label']} has no setting '{asked}'. Neutral settings: {offered}; "
                     "or use one of the renderer's own parameter names (inspect_plugin_instance lists them).")
            raw = native_value(known[param], value, f"settings.{asked}", neutral)
            if param in state["values"] and _same(state["values"][param], raw):
                continue
            self.plan.write(state, known[param], raw)
        return sorted(values)

    def _switch(self, name: str, binding: dict[str, Any], value: Any) -> None:
        """Turn a map in one of the renderer's chains on or off (Arnold's denoiser among its imagers)."""
        if type(value) is not bool:
            fail("BAD_PARAM", f"settings.{name} takes true or false.")
        chain = binding["chain"]
        found, last, link = _chained(binding)
        if found is not None:
            if found["values"].get(binding["param"]) is not value:
                self.plan.write(found, Schemas.prop(found, binding["param"]), value)
        elif value:
            if last["values"].get(link) is not None:
                fail("UNSUPPORTED", f"{self.preset['label']}'s {chain['from']} holds a map that takes no input, so "
                     f"{name} has nowhere to go; add it by hand.")
            spec, ident = {"super": "texmap", "class": list(chain["add"])}, f"setting.{name}"
            self.plan.create(ident, spec, self.schemas.of(spec))
            self.plan.write(last, Schemas.prop(last, link), {"created": ident})
            if link == chain["link"]:
                for other, wanted in (chain.get("with") or {}).items():
                    self.plan.write(last, Schemas.prop(last, other), wanted)


def _chained(binding: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """(the map a chain setting switches, or None; the end of the chain and the slot a new one goes in)."""
    chain = binding["chain"]
    last, link = _inspect({"root": "renderer"}, [chain["from"]]), chain["from"]
    for _ in range(32):
        ref = last["values"].get(link)
        if not isinstance(ref, dict):
            break
        state = _inspect(ref, sorted({binding["param"], chain["link"], *(chain.get("with") or ())}))
        if tuple(state["identity"]["class_id"]) in {tuple(item) for item in chain["classes"]}:
            return state, last, link
        if not any(prop["name"] == chain["link"] for prop in state["properties"]):
            break
        last, link = state, chain["link"]
    return None, last, link


def _read_settings(preset: dict[str, Any], names: Any, active_only: bool = False) -> dict[str, Any]:
    """Settings of the renderer as they are, by neutral name or the renderer's own."""
    bound = preset.get("settings") or {}
    bindings = {name: presets.binding_of(bound[name]) if name in bound else {"param": name} for name in names}
    plain = {name: binding for name, binding in bindings.items() if "chain" not in binding}
    out: dict[str, Any] = {}
    for name, binding in bindings.items():
        if "chain" in binding:
            found = _chained(binding)[0]
            out[name] = bool(found and found["values"].get(binding["param"]))
    if plain:
        values = _inspect({"root": "renderer"}, sorted({b["param"] for b in plain.values()} |
                                                       {other for b in plain.values() for other in b.get("with") or ()}))["values"]
        for name, binding in plain.items():
            active = all(_same(values.get(other), wanted) for other, wanted in (binding.get("with") or {}).items())
            if binding["param"] in values and (active or not active_only):
                out[name] = _decode_setting(binding, values[binding["param"]])
    return {name: out[name] for name in sorted(out)}


# ── Tone mapping ─────────────────────────────────────────────────
# The view 3ds Max's color management puts on the pictures it saves: the scene's, whatever renders.

def _view_script(body: str) -> list[str]:
    from ...server import client

    # 2024's OCIO modes are left alone: with them on it reads textures without their sRGB curve, and the camera's
    # exposure encodes the picture before the view does. 2025 has one conversion for every file; later ones have
    # their own for linear files, which stays.
    script = ('(if (maxVersion())[1] < 27000 or ColorPipelineMgr == undefined then "missing" else (local m = ColorPipelineMgr, c = "", d = "", v = ""; '
              'local typed = try (m.GetDefaultOutputConversion fileType:#GammaEncoded; true) catch (false); '
              + body + 'local k = if typed then m.GetDefaultOutputConversion colorSpace:&c display:&d viewTransform:&v fileType:#GammaEncoded '
              'else m.GetDefaultOutputConversion colorSpace:&c display:&d viewTransform:&v; '
              '(m.Mode as string) + "|" + (k as string) + "|" + v))')
    return str(client.send_command(script, cmd_type="maxscript").get("result", "")).strip('"').split("|")


def tone_mapping_now() -> str | None:
    """"aces", "none" or the name of another view; None before 3ds Max 2025, which has none that work."""
    parts = _view_script("")
    if len(parts) != 3:
        return None
    _, conversion, view = parts
    if conversion != "displayViewTransform" or view in ("Un-tone-mapped", "Raw"):
        return "none"
    return "aces" if view.upper().startswith("ACES") else view


def set_tone_mapping(value: Any) -> str:
    """Put the ACES view, no view or a named one on saved pictures; returns what it changed, "" for nothing."""
    from ...core.maxscript import safe_string

    if not isinstance(value, str) or not value:
        fail("BAD_PARAM", 'tone_mapping is "aces", "none" or the name of a view of the color configuration.')
    wanted = value.lower()
    now = tone_mapping_now()
    if now is None:
        fail("UNSUPPORTED", "tone_mapping needs 3ds Max 2025 or later: with OCIO on, 2024 reads textures wrongly and "
             "brightens the picture.")
    if now.lower() == wanted:
        return ""
    pattern = {"aces": "ACES*SDR*", "none": "Un-tone-mapped"}.get(wanted, safe_string(value))
    # Color values keep their meaning: the space they are rendered in stays the one it was.
    parts = _view_script(
        'local space = m.RenderingColorSpace, was = m.Mode; '
        'fn views m = (local all = m.GetDisplayList(); if all.count == 0 then #() else ('
        'local display = if (findItem all "sRGB") > 0 then "sRGB" else all[1]; '
        f'for n in (m.GetViewList display) where matchPattern n pattern:"{pattern}" collect #(display, n))); '
        'local found = if (matchPattern (was as string) pattern:"OCIO*") then (views m) else #(); '
        'if found.count == 0 do (m.Mode = #OCIO_Default; '
        'if (findItem (m.GetRenderingColorSpaceList()) space) > 0 do m.RenderingColorSpace = space; found = views m; '
        'if found.count == 0 do m.Mode = was); '
        'if found.count > 0 do (d = found[1][1]; v = found[1][2]; '
        'if typed then m.SetDefaultOutputConversion #DisplayViewTransform colorSpace:&c display:&d viewTransform:&v fileType:#GammaEncoded '
        'else m.SetDefaultOutputConversion #DisplayViewTransform colorSpace:&c display:&d viewTransform:&v); ')
    after = tone_mapping_now()
    if after is None or after.lower() != wanted:
        fail("BAD_PARAM", f"The color configuration has no view {value!r}; the scene keeps {now!r}.")
    return (f"saved pictures go through the {parts[2]} view (3ds Max's color management, {parts[0]}; rendering space "
            "unchanged). This is a setting of the scene and not undoable"
            + ("" if wanted == "none" else "; tone_mapping=\"none\" takes the view off"))


def _matches_name(pattern: str, name: str) -> bool:
    """MAXScript's matchPattern: * and ?, ignoring case."""
    import fnmatch

    return fnmatch.fnmatchcase(name.lower(), pattern.lower().replace("[", "[[]"))


def _file(value: Any, extensions: list[str], label: str) -> str:
    """An existing file of an accepted type, as the absolute path the plugin stores and reads back."""
    if not isinstance(value, str) or not value:
        fail("BAD_PARAM", f"{label} is a file path.")
    path = Path(value).expanduser().resolve()
    if path.suffix.lower() not in [ext.lower() for ext in extensions]:
        fail("BAD_PARAM", f"{label} takes {', '.join(extensions)} files.")
    if not path.is_file():
        fail("NOT_FOUND", f"{label}: no file at {path}")
    return str(path)


# ── Readback ─────────────────────────────────────────────────────

def _round(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 4) + 0.0  # + 0.0 turns -0.0 into 0.0
    if isinstance(value, (list, tuple)):
        return [_round(v) for v in value]
    return value


def read_objects(recipe: dict[str, Any], main_ref: dict[str, Any], schemas: Schemas,
                 environment: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(neutral fields, main-object values) of an existing recipe instance."""
    used = recipe_params(recipe)
    main = presets.main_object(recipe)
    states = {main: _inspect(main_ref, sorted(used[main]))}
    links = _links(recipe)
    for part, spec in recipe["objects"].items():
        if part == main:
            continue
        if recipe.get("environment") == "@" + part:
            bound = _environment_part(recipe, part, environment)
            if bound is not None:
                states[part] = _inspect(bound, sorted(used[part]))
            continue
        holder, param = links.get(part, (None, None))
        ref = states.get(holder, {}).get("values", {}).get(param) if holder else None
        if isinstance(ref, dict) and tuple(ref.get("class_ref", {}).get("class_id", ())) == tuple(spec["class"]):
            states[part] = _inspect(ref, sorted(used[part]))
    values = {obj: state["values"] for obj, state in states.items()}
    fields = decode(recipe, values, {obj: schemas.of(spec) for obj, spec in recipe["objects"].items()})
    return fields, values[main]


def summarize(kind: str, name: str | None, fields: dict[str, Any], matrix: Any = None,
              aim: str = "-z") -> dict[str, Any]:
    out: dict[str, Any] = {"kind": kind}
    if name:
        out["name"] = name
    out.update({k: _round(v) for k, v in fields.items()})
    if matrix is not None:
        position = list(matrix[3])
        out["position"] = _round(position)
        if aim == "-z":
            out["direction"] = _round([-x for x in matrix[2]])
            roll = roll_of(matrix) if kind == "camera" else None
            if roll and abs(roll) > .005:
                out["roll"] = _round(roll)
        elif aim == "from_position" and any(abs(x) > 1e-9 for x in position):
            # It shines at the world origin from where it stands.
            travel = _normalize([-x for x in position], "position")
            out["direction"] = _round(travel)
            out["elevation"] = _round(math.degrees(math.asin(max(-1.0, min(1.0, -travel[2])))))
            out["azimuth"] = _round(math.degrees(math.atan2(-travel[0], -travel[1])) % 360)
    return out


def scene_nodes() -> list[dict[str, Any]]:
    """Every light and camera node: handle, superclass, name and world matrix rows."""
    from ...server import client

    script = ('(local s = stringstream ""; for o in objects where (superclassof o == light or superclassof o == camera) do '
              '(local m = o.transform; format "%|%|%|%|%|%|%\\n" (getHandleByAnim o) (superclassof o) m.row1 m.row2 m.row3 m.row4 o.name to:s); '
              "s as string)")
    text = str(client.send_command(script, cmd_type="maxscript").get("result", ""))
    nodes = []
    for line in text.splitlines():
        parts = line.split("|", 6)
        if len(parts) != 7:
            continue
        rows = [[float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:e[-+]?\d+)?", row)] for row in parts[2:6]]
        if any(len(row) != 3 for row in rows):
            continue
        nodes.append({"handle": int(re.sub(r"\D", "", parts[0]) or 0), "super": parts[1].strip().lower(),
                      "name": parts[6], "matrix": rows})
    return nodes


def recognize(preset: dict[str, Any], node: dict[str, Any], schemas: Schemas,
              environment: dict[str, Any] | None = None) -> dict[str, Any]:
    """A light or camera node as its neutral summary, or its class when no recipe covers it."""
    owner = {"node": {"handle": node["handle"]}, "scope": "base_object"}
    identity = api.inspect(owner_ref=owner, fields=["__identity_only__"], limit=1)["identity"]
    for kind, recipe in preset["recipes"].items():
        main = recipe["objects"][presets.main_object(recipe)]
        if main["super"] != node["super"] or not matches(recipe, identity["class_id"]):
            continue
        fields, main_values = read_objects(recipe, owner, schemas, environment)
        if matches(recipe, identity["class_id"], main_values):
            return summarize(kind, node["name"], fields, node["matrix"], recipe.get("aim", "none"))
    return {"name": node["name"], "class": identity["name"], "kind": None,
            "note": "not one of this renderer's preset kinds; read it with inspect_plugin_instance"}


def _decode_setting(binding: dict[str, Any] | None, value: Any) -> Any:
    """Undo a setting binding's scale on readback (e.g. Corona time_limit_s in ms -> s)."""
    if binding is not None and isinstance(value, (int, float)) and not isinstance(value, bool):
        scale = binding.get("scale")
        if scale:
            value = value / float(scale)
        named = [name for name, number in (binding.get("values") or {}).items() if number == value]
        value = named[0] if named else value
    if binding is not None and binding.get("invert") and type(value) is bool:
        value = not value
    return _round(value)


def describe() -> dict[str, Any]:
    """The renderer, what its preset offers, and the lights, environment, cameras and settings in the scene."""
    ctx = context()
    renderer = ctx.get("renderer")
    preset = preset_of(renderer)
    out: dict[str, Any] = {
        "renderer": ({"name": renderer["name"], "label": renderer["label"], "preset": preset["id"] if preset else None}
                     if renderer else None),
        "switch_to": switch_choices(ctx["renderers"]),
        "meters_per_unit": round(ctx["meters_per_unit"], 6),
    }
    if presets.problems():
        out["preset_problems"] = presets.problems()
    if preset is None:
        out["note"] = ("No preset serves this renderer, so render_setup cannot build for it. Switch with "
                       "render_setup(renderer=...), or add a preset file to " + str(presets.user_dir()) + ".")
        return out
    # One line per kind: what it needs, what else it takes, its intensity units and how it is placed.
    kinds: dict[str, str] = {}
    for kind, recipe in preset["recipes"].items():
        needs = list(recipe.get("requires") or ())
        also = [name for name in sorted(recipe.get("fields") or {}) if name not in needs]
        main_super = recipe["objects"][presets.main_object(recipe)]["super"]
        if main_super == "material":
            needs = ["objects"] + needs
        if recipe.get("exposure"):
            also = sorted(set(also) | {"ev", "iso", "shutter", "exposure_comp"})
        if recipe.get("white_balance"):
            also = sorted(set(also) | {"white_balance"})
        parts = ([f"needs {', '.join(needs)}"] if needs else []) + ([f"takes {', '.join(also)}"] if also else [])
        rule = recipe.get("intensity")
        if rule:
            cal = rule.get("calibrated") or {}
            unit_set = set(rule["units"]) | set(cal)
            if unit_set & set(PHOTOMETRIC):
                unit_set |= {"lm", "nits"} if main_super == "material" else {"lm", "cd"} | (set() if kind == "point" else {"nits"})
            units = sorted(unit_set) + [f"{unit} (approximate)" for unit in sorted(rule.get("approx") or {})]
            default = rule.get("default")
            parts.append(f"intensity in {', '.join(units)}" + (f" (default {default['value']:g} {default['unit']})" if default else ""))
        place = recipe.get("aim", "none")
        main = recipe["objects"][presets.main_object(recipe)]["super"]
        parts.append("placed by position and aim_at or direction" if place == "-z" else
                     "placed by elevation and azimuth, or direction" if place == "from_position" else
                     "placed by position only" if main in ("light", "camera") else
                     "a material given to objects=[names or 'Globe_*']" if main == "material" else "not a scene object")
        kinds[kind] = "; ".join(parts)
    out["kinds"] = kinds
    out["settings"] = sorted(preset.get("settings") or {})
    out["quality"] = sorted(preset.get("quality") or {})
    out["exposure_presets"] = {k: v["ev"] for k, v in photo.EXPOSURE_PRESETS.items()}
    out["light_presets"] = sorted(photo.LIGHT_PRESETS)
    if preset.get("notes"):
        out["notes"] = list(preset["notes"])
    schemas = Schemas()
    current = _read_settings(preset, preset.get("settings") or {}, active_only=True)
    view = tone_mapping_now()
    if view is not None:
        out["settings"] = sorted([*out["settings"], "tone_mapping"])
        current["tone_mapping"] = view
    out["current_settings"] = current
    nodes = scene_nodes()
    listed = [recognize(preset, node, schemas, ctx.get("environment")) for node in nodes[:MAX_LISTED]]
    out["lights"] = [entry for entry, node in zip(listed, nodes) if node["super"] == "light"]
    out["cameras"] = [entry for entry, node in zip(listed, nodes) if node["super"] == "camera"]
    if len(nodes) > MAX_LISTED:
        out["not_listed"] = len(nodes) - MAX_LISTED
    env = ctx.get("environment")
    if env:
        out["environment"] = {"class_id": env["class_ref"]["class_id"], "enabled": ctx.get("environment_enabled")}
        for kind, recipe in preset["recipes"].items():
            target = recipe.get("environment")
            if target and target[1:] == presets.main_object(recipe) and matches(recipe, env["class_ref"]["class_id"]):
                fields, main_values = read_objects(recipe, {"root": "environment"}, schemas)
                if matches(recipe, env["class_ref"]["class_id"], main_values):
                    out["environment"] = {**summarize(kind, None, fields), "enabled": ctx.get("environment_enabled")}
    return out


# ── Applying ─────────────────────────────────────────────────────

def _preset_id(renderer: dict[str, Any]) -> str | None:
    """The id of the preset naming this renderer. The fallback names none, so it neither lists
    every installed renderer as a switch choice nor makes its own id match them all."""
    return (presets.for_renderer(renderer["class_id"], fallback=False) or {}).get("id")


def _plain(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def switch_choices(renderers: list[dict[str, Any]]) -> dict[str, str]:
    """What render_setup(renderer=...) takes, each with the renderer's label.

    A preset id names its renderer when one installed renderer has that preset. Where
    several share it (V-Ray and V-Ray GPU), each goes by its own name instead.
    """
    sharing: dict[str, int] = {}
    for renderer in renderers:
        if _preset_id(renderer):
            sharing[_preset_id(renderer)] = sharing.get(_preset_id(renderer), 0) + 1
    return {(_preset_id(r) if sharing[_preset_id(r)] == 1 else r["name"]): r["label"]
            for r in renderers if _preset_id(r)}


def find_renderers(requested: str, renderers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The installed renderers `requested` names: by name or label, else preset id, else the label's start.

    Punctuation and case are ignored. A label carries its version ("V-Ray GPU 7, update 4"),
    so its start names the renderer too: "V-Ray GPU", "vray gpu".
    """
    wanted = _plain(requested)
    if not wanted:
        return []
    return ([r for r in renderers if wanted in (_plain(r["name"]), _plain(r["label"]))]
            or [r for r in renderers if _preset_id(r) == requested.strip().lower()]
            or [r for r in renderers if _plain(r["label"]).startswith(wanted)])


def target_renderer(requested: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """The one installed renderer `requested` names: a preset id, or a renderer's name or label."""
    found = find_renderers(requested, ctx["renderers"])
    if len(found) != 1:
        names = ", ".join(r["name"] + (f" = {r['label']}" if _plain(r["label"]) != _plain(r["name"]) else "")
                          + (f" ({_preset_id(r)})" if _preset_id(r) else "") for r in ctx["renderers"])
        fail("NOT_FOUND" if not found else "AMBIGUOUS",
             f"renderer {requested!r} names {len(found)} installed renderers. Installed: {names}.")
    return found[0]


def switch_renderer(target: dict[str, Any], ctx: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Make `target` the production renderer: the context after it, and the bridge's ref to
    the renderer it replaced (None when nothing changed, or when the bridge keeps none)."""
    current = ctx.get("renderer")
    if current and tuple(current["class_id"]) == tuple(target["class_id"]):
        return ctx, None
    result = api.native("native:assign_renderer", {"class_ref": {"superclass_id": presets.SUPERCLASSES["renderer"],
                                                                 "class_id": list(target["class_id"])}})
    return result["context"], result.get("replaced")


def restore_renderer(replaced: dict[str, Any] | None, before: dict[str, Any] | None, now: dict[str, Any]) -> str:
    """Put back the renderer a failed call replaced, with the settings it had. Returns what
    to add to the failure when the switch stays; nothing when the renderer is back."""
    reason = "this 3ds Max bridge keeps no replaced renderer"
    if replaced is not None:
        try:
            api.native("native:assign_renderer", {"restore": replaced})
            return ""
        except Exception as exc:  # noqa: BLE001 - reported beside the failure that brought us here
            reason = str(exc)
    was = f" (it was {before['label']})" if before else ""
    return f" The production renderer is now {now['label']}{was} and could not be put back: {reason}."


def _asked_items(lights: Any, sun: Any, environment: Any, camera: Any) -> list[tuple[str, str, Any, int]]:
    """(slot, kind, spec, index) for everything a call creates or updates, in report order."""
    asked: list[tuple[str, str, Any, int]] = []
    for index, spec in enumerate(lights or []):
        kind = light_kind(spec.get("kind")) if isinstance(spec, dict) else None
        if kind is not None and not isinstance(kind, str) or not kind and not (isinstance(spec, dict) and spec.get("name")):
            fail("BAD_PARAM", "Each light needs a kind, e.g. {'kind': 'sphere', 'radius': 5, ...}; one that exists "
                 "keeps its own when only its name is given.")
        asked.append(("lights", kind or "", spec, index))
    for slot, spec, default_kind in (("sun", sun, "sun"), ("environment", environment, "hdri"), ("camera", camera, "camera")):
        if spec is not None:
            asked.append((slot, (spec.get("kind") if isinstance(spec, dict) else None) or default_kind, spec, 0))
    return asked


def apply(*, renderer: str = "", quality: str = "", settings: dict[str, Any] | None = None,
          lights: list[dict[str, Any]] | None = None, sun: dict[str, Any] | None = None,
          environment: dict[str, Any] | None = None, camera: dict[str, Any] | None = None,
          distance_unit: str = "scene") -> dict[str, Any]:
    """Switch renderer, then create or update everything asked for in one transaction.

    Assigning a renderer is not undoable and discards the settings of the one it replaces.
    So what the target's preset alone decides is refused before the switch, and a call that
    fails after it gets the renderer it replaced back.
    """
    ctx = context()
    before = ctx.get("renderer")
    target = target_renderer(renderer, ctx) if renderer else before
    preset = active_preset({**ctx, "renderer": target})
    levels = preset.get("quality") or {}
    if quality and quality not in levels:
        fail("BAD_PARAM", f"{preset['label']} has no quality '{quality}'. Levels: {', '.join(sorted(levels)) or 'none'}.")
    asked = _asked_items(lights, sun, environment, camera)
    for _, kind, spec, _ in asked:
        if not isinstance(spec, dict):
            fail("BAD_PARAM", f"A {kind} is described by a dict of fields.")
        if kind:
            recipe_of(preset, kind)
    distance_scale(distance_unit, ctx)

    replaced: dict[str, Any] | None = None
    if renderer:
        ctx, replaced = switch_renderer(target, ctx)
    switched = bool(renderer) and (not before or tuple(before["class_id"]) != tuple(ctx["renderer"]["class_id"]))
    try:
        out = _apply(ctx, preset, quality, settings, asked, distance_unit)
    except Exception as exc:
        left = restore_renderer(replaced, before, ctx["renderer"]) if switched else ""
        if left:
            code, text = getattr(exc, "code", None) or "FAILED", str(exc)
            raise api.PluginGuardError(code, text[len(code) + 2:] + left if text.startswith(code + ": ") else text + left) from exc
        raise
    if replaced is not None:
        try:
            api.native("native:assign_renderer", {"release": replaced})
        except Exception:  # noqa: BLE001 - the work is committed; the bridge lets go at its next assignment
            pass
    if renderer:
        out["renderer"]["switched"] = switched
        if switched and "undo" in out:
            out["undo"] += " (the renderer switch itself is not undoable)"
    return out


_EXPOSURE_UNDO = 'undo "MCP render_setup exposure" on'
_NEXT_OPERATOR = ("op = if isProperty op #colorMappingOperator_nextOperator then "
                  "op.colorMappingOperator_nextOperator else undefined")


def _sync_exposure_control(entries: list[dict[str, Any]]) -> tuple[list[str], bool]:
    """Make the scene's exposure control or tone mapping honour the camera's EV100.

    Returns (notes, own_step). Only what differs is written, in an undo block of its own, and the
    notes name what it replaced. own_step is true when that block is a second undo step after the
    patch: inside a script's single step (theHold.SuperLevel above 0) it is part of that one.
    """
    from ...server import client

    notes: list[str] = []
    own_step = False
    # Merge multiple entries (e.g., ev + wb on the same camera) by kind.
    merged: dict[str, dict[str, Any]] = {}
    for entry in entries:
        slot = merged.setdefault(entry["kind"], dict(entry))
        slot.update(entry)

    def run(script: str) -> list[str]:
        return str(client.send_command(script, cmd_type="maxscript").get("result", "")).replace('"', "").split("|")

    for kind, info in merged.items():
        if kind == "physical":
            wanted = ("ec.active = true; ec.use_physical_camera_controls = true; "
                      "if isProperty ec #use_global_ev do ec.use_global_ev = 0")
            res = run(
                "(local ec = sceneExposureControl.exposureControl; "
                "local was = if ec == undefined then \"\" else ((classof ec) as string); "
                "local outcome = \"kept\"; "
                "if classof ec != Physical_Camera_Exposure_Control then ("
                f"{_EXPOSURE_UNDO} (ec = Physical_Camera_Exposure_Control(); "
                f"sceneExposureControl.exposureControl = ec; {wanted}); "
                "outcome = \"activated\") "
                "else if (not ec.active) or (not ec.use_physical_camera_controls) or "
                "(isProperty ec #use_global_ev and ec.use_global_ev != 0) then ("
                f"{_EXPOSURE_UNDO} ({wanted}); outcome = \"adjusted\"); "
                "outcome + \"|\" + was + \"|\" + ((theHold.SuperLevel()) as string))"
            ) + ["", ""]
            if res[0] == "activated":
                notes.append(f"replaced the scene's {res[1]} with Physical_Camera_Exposure_Control so the Physical "
                             "Camera EV100 takes effect" if res[1] else
                             "activated Physical_Camera_Exposure_Control so Physical Camera EV100 takes effect")
            elif res[0] == "adjusted":
                notes.append("set Physical_Camera_Exposure_Control to follow the camera so its EV100 takes effect")
            own_step = own_step or (res[0] in ("activated", "adjusted") and res[2].strip() == "0")
        elif kind == "corona":
            # A reading pass counts the enabled operators each value reaches (a pipeline without one is
            # not exposed by it) and whether anything differs; only then does the undo block write.
            read, write = [], []
            simple_ev = wb = None
            if "ev" in info:
                simple_ev = math.log2(photo.LUMENS_PER_WATT_555NM / photo.SATURATION_K) - float(info["ev"])
                read.append("if isProperty op #colorMappingOperator_simpleExposure do ("
                            "if op.colorMappingOperator_enabled do nEv += 1; "
                            "if prevEv == undefined do prevEv = op.colorMappingOperator_simpleExposure; "
                            f"if abs (op.colorMappingOperator_simpleExposure - ({simple_ev:.6f})) > 0.00001 do need = true);")
                write.append("if isProperty op #colorMappingOperator_simpleExposure do "
                             f"op.colorMappingOperator_simpleExposure = {simple_ev:.6f};")
            if "wb" in info:
                wb = float(info["wb"])
                read.append("if isProperty op #colorMappingOperator_colorTemperature do ("
                            "if op.colorMappingOperator_enabled do nWb += 1; "
                            "if prevWb == undefined do prevWb = op.colorMappingOperator_colorTemperature; "
                            f"if abs (op.colorMappingOperator_colorTemperature - ({wb:.2f})) > 0.01 do need = true);")
                write.append("if isProperty op #colorMappingOperator_colorTemperature do "
                             f"op.colorMappingOperator_colorTemperature = {wb:.2f};")
            res = run(" ".join([
                "(local r = renderers.current; local nEv = 0; local nWb = 0; local need = false; local wasOn = true;",
                "local prevEv = undefined; local prevWb = undefined;",
                "if classof r == Corona and isProperty r #colorMap_pipeline do (",
                "wasOn = r.colorMap_enabled; if not wasOn do need = true;",
                "local op = r.colorMap_pipeline; local guard = 0;",
                "while op != undefined and guard < 32 do (guard += 1;", *read, _NEXT_OPERATOR + ");",
                f"if need do {_EXPOSURE_UNDO} (r.colorMap_enabled = true; op = r.colorMap_pipeline; guard = 0;",
                "while op != undefined and guard < 32 do (guard += 1;", *write, _NEXT_OPERATOR + ")));",
                "(nEv as string) + \"|\" + (nWb as string) + \"|\" + (need as string) + \"|\" + (wasOn as string) + \"|\" +",
                "((theHold.SuperLevel()) as string) + \"|\" + (prevEv as string) + \"|\" + (prevWb as string))",
            ])) + [""] * 7
            took_ev, took_wb = (int(x) if x.strip().isdigit() else 0 for x in res[:2])
            changed = res[2].strip() == "true"

            def was(text: str, now: float, tolerance: float) -> float | None:
                """The value an operator had, when the call changed it."""
                try:
                    before = float(text)
                except ValueError:
                    return None
                return before if changed and abs(before - now) > tolerance else None

            if changed and res[3].strip() == "false":
                notes.append("switched Corona's tone mapping on (it was off)")
            if simple_ev is not None:
                before = was(res[5], simple_ev, 1e-4)
                notes.append(f"aligned Corona tone mapping exposure to EV100 {float(info['ev']):g}"
                             + (f" (its Simple Exposure was {before:.4g})" if before is not None else "") if took_ev else
                             "Corona's tone mapping has no enabled Simple Exposure operator: the EV100 is on the camera's "
                             "ISO, f-stop and shutter only and exposes the frame through a Photographic Exposure operator")
            if wb is not None:
                before = was(res[6], wb, 0.01)
                if not took_wb:
                    notes.append("Corona's tone mapping has no enabled White Balance operator: white_balance was not applied")
                elif before is not None:
                    notes.append(f"set Corona's tone mapping white balance to {wb:g} K (it was {before:g} K)")
            own_step = own_step or (changed and res[4].strip() == "0")
    return notes, own_step


def _apply(ctx: dict[str, Any], preset: dict[str, Any], quality: str, settings: dict[str, Any] | None,
           asked: list[tuple[str, str, Any, int]], distance_unit: str) -> dict[str, Any]:
    """Compile the call against the active renderer and apply it as one plugin_patch."""
    call_context: dict[str, Any] = {
        "lights": [spec for slot, _, spec, _ in asked if slot == "lights"],
        "sun": next((spec for slot, _, spec, _ in asked if slot == "sun"), None),
        "environment": next((spec for slot, _, spec, _ in asked if slot == "environment"), None),
    }
    compiler = Compiler(ctx, preset, distance_unit, call_context=call_context)
    out: dict[str, Any] = {"renderer": {"name": ctx["renderer"]["name"], "preset": preset["id"]}}

    wanted_settings: dict[str, Any] = {}
    if quality:
        wanted_settings.update((preset.get("quality") or {})[quality])
    wanted_settings.update(settings or {})
    tone = wanted_settings.pop("tone_mapping", None)
    if tone is not None:
        # Not part of the patch, so a call that fails must not have changed it: refused here, set at the end.
        if not isinstance(tone, str) or not tone or tone_mapping_now() is None:
            set_tone_mapping(tone)

    slots: list[str] = []  # where each item is reported, in the order they were added
    for slot, kind, spec, index in asked:
        compiler.add(kind, spec, index)
        slots.append(slot)

    # On Arnold, Physical_Camera_Exposure_Control requires imagers not to be ignored (where this
    # MAXtoA has the switch: a setting the caller never named must not fail the call).
    if (preset["id"] == "arnold" and "ignore_imagers" not in wanted_settings
            and any(e["kind"] == "physical" for e in compiler.post_exposure)
            and any(p["name"] == "ignore_imagers" for p in _inspect({"root": "renderer"}, ["ignore_imagers"])["properties"])):
        wanted_settings["ignore_imagers"] = False
    written = compiler.settings(wanted_settings)

    if compiler.plan.empty and not compiler.post_exposure:
        if written:
            out["settings"] = "unchanged"
        # Nothing to write, but what an item has to say still reaches the caller.
        for item, slot in zip(compiler.items, slots):
            if item.notes:
                entry = {"kind": item.kind, "action": "unchanged", "notes": list(item.notes)}
                if slot == "lights":
                    out.setdefault("lights", []).append(entry)
                else:
                    out[slot] = entry
        _tone(out, tone, alone=not (asked or written))
        return out
    applied = api.native("native:plugin_patch", compiler.plan.payload()) if not compiler.plan.empty else {}
    # The patch is committed from here on: nothing below may fail the call, or it would report a
    # failure for work that is in the scene (and take a renderer switch back from under it).
    exposure_notes: list[str] = []
    exposure_step = False
    if compiler.post_exposure:
        try:
            exposure_notes, exposure_step = _sync_exposure_control(compiler.post_exposure)
        except Exception as exc:  # noqa: BLE001 - see above
            exposure_notes = [f"the camera is set, but the scene's exposure control could not be aligned to it: {exc}"]
    resources = {r["id"]: r for r in applied.get("resources") or []}
    moved = {t["node_ref"]["name"]: t["matrix"] for t in applied.get("transforms") or []}
    schemas = compiler.schemas
    for item, slot in zip(compiler.items, slots):
        if item.bound:
            out[slot] = {"kind": item.kind, "action": "bound", "map": item.spec["map"].get("class_ref")}
            continue
        main_id = item.ident(item.main)
        resource = resources.get(main_id)
        if resource is not None:
            item.node = resource.get("node_ref") or item.node
            matrix = resource.get("matrix")
            owner = resource["owner_ref"]
        else:
            matrix = moved.get((item.node or {}).get("name"))
            owner = item.existing[item.main]["owner_ref"]
        try:
            fields, _ = read_objects(item.recipe, owner, schemas, (applied.get("context") or {}).get("environment"))
            entry = summarize(item.kind, (item.node or {}).get("name") or (item.name if item.is_node or item.worn else None),
                              fields, matrix, item.recipe.get("aim", "none"))
            if item.worn:
                entry["objects"] = [target["name"] for target in item.targets]
        except Exception as exc:  # noqa: BLE001 - the change is committed and verified; only this report failed
            entry = {"kind": item.kind, "name": item.name, "committed": True, "read_error": str(exc)}
        entry["action"] = "created" if item.created else "updated"
        notes = list(item.notes) + (exposure_notes if slot == "camera" else [])
        if notes:
            entry["notes"] = notes
        if slot == "lights":
            out.setdefault("lights", []).append(entry)
        else:
            out[slot] = entry
    if written:
        try:
            out["settings"] = _read_settings(preset, wanted_settings)
        except Exception as exc:  # noqa: BLE001 - the change is committed; only this report failed
            out["settings"] = {"committed": True, "read_error": str(exc)}
    _tone(out, tone)
    out["undo"] = ("two steps: the objects and settings, then the exposure control"
                   if exposure_step and not compiler.plan.empty else "one step")
    return out


# ── Rendering ────────────────────────────────────────────────────

def _tone(out: dict[str, Any], tone: Any, alone: bool = False) -> None:
    """Set the tone mapping a call asked for, once the rest of it is in the scene."""
    if tone is None:
        return
    try:
        did = set_tone_mapping(tone)
    except Exception as exc:  # noqa: BLE001 - the rest of the call is committed, so it is no failure of the call
        if alone:
            raise
        out["tone_mapping"] = {"error": str(exc)}
        return
    out["tone_mapping"] = {"view": tone_mapping_now(), **({"note": did} if did else {"unchanged": True})}


def render_dir() -> Path:
    folder = Path(tempfile.gettempdir()) / "3dsmax-mcp" / "renders"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _all_black(file: str) -> bool:
    """Whether a picture Pillow reads has nothing in it."""
    try:
        from PIL import Image

        with Image.open(file) as picture:
            return max(high for _low, high in picture.convert("RGB").getextrema()) <= 1
    except Exception:  # an EXR, or no Pillow here
        return False


def _script_time() -> float | None:
    """Seconds a render may take before the script that asks for it runs out of time; None outside a script."""
    from ...mx import _runtime

    run = getattr(_runtime._local, "run", None)
    if run is None or run.deadline is None:
        return None
    left = run.deadline - time.monotonic()
    return max(1.0, left - min(5.0, left / 10))  # stopping takes the renderer a moment too


def _stopped(result: dict[str, Any], by_script: bool) -> str:
    """What to say of a render that was ended before it was finished."""
    after = f"after {result.get('seconds', 0):g} s"
    if result.get("why") != "time_limit":
        text = f"The render was cancelled {after}."
    elif by_script:
        text = f"The render was stopped {after}: the time of the script that started it (timeout_s) was running out."
    else:
        text = f"The render was stopped {after}, at its time_limit of {result.get('time_limit', 0):g} s."
    if not result.get("file"):
        return text + " There is no picture of it."
    return text + (" The file is all black: nothing was drawn yet." if _all_black(result["file"])
                   else " The file is the picture so far.")


def render(spec: Any, job: str = "") -> dict[str, Any]:
    """Render one frame and return where it was written; a long render returns a job to wait on."""
    from ...server import client

    if job:
        outcome = jobs.resume(client, "render_setup", job, wait_seconds=jobs.MAX_WAIT_SECONDS)
    else:
        spec = {} if spec is True else dict(spec)
        unknown = set(spec) - {"camera", "size", "output", "frame", "time_limit", "wait_seconds"}
        if unknown:
            fail("BAD_PARAM", "render takes camera, size, output, frame, time_limit and wait_seconds, "
                              f"not {', '.join(sorted(unknown))}.")
        size = spec.get("size") or [1280, 720]
        if (not isinstance(size, (list, tuple)) or len(size) != 2
                or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in size)):
            fail("BAD_PARAM", "size is [width, height] in pixels.")
        limit, script_time = spec.get("time_limit"), _script_time()
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                                  or not math.isfinite(limit) or limit <= 0):
            fail("BAD_PARAM", "time_limit is a number of seconds above 0.")
        by_script = script_time is not None and (limit is None or script_time < limit)
        if by_script:
            limit = script_time
        output = spec.get("output") or str(
            render_dir() / f"render_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{uuid4().hex[:8]}.jpg")
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"width": size[0], "height": size[1], "output_path": str(output).replace("\\", "/")}
        camera = spec.get("camera")
        if camera is not None:
            payload["camera"] = camera if isinstance(camera, (str, dict, int)) else getattr(camera, "name", str(camera))
        if spec.get("frame") is not None:
            payload["frame"] = int(spec["frame"])
        if limit is not None:
            payload["time_limit"] = limit
        preset = preset_of(context().get("renderer")) or {}
        changed, rendered = [], None
        if preset.get("textures"):
            during, changed, rendered = textures.refresh(client, preset["textures"])
            if during:
                payload["during"] = during
        outcome = jobs.start(client, "render_setup", "native:render_scene", payload,
                             wait_seconds=float(spec.get("wait_seconds", jobs.MAX_WAIT_SECONDS)),
                             timeout=max(3600, (limit or 0) + 60),
                             context={"output": payload["output_path"], "changed": changed, "limit": limit,
                                      "by_script": by_script})
        if rendered is not None:
            rendered()
    if outcome.running:
        return {**outcome.running, "hint": f"Still rendering. Call render_setup(job='{outcome.running['job']}') to wait "
                                           "again; never start the render a second time."}
    import json as _json

    result = outcome.response.get("result", {})
    result = _json.loads(result) if isinstance(result, str) else dict(result)
    output, limit, notes = outcome.context.get("output"), outcome.context.get("limit"), []
    file = result.pop("outputFile", None)
    if "seconds" not in result:  # a bridge from before time_limit: it names the path even with no file there
        file = file or output
    if file:
        result["file"] = file
    if result.get("status") == "stopped":
        result["warning"] = _stopped(result, bool(outcome.context.get("by_script")))
    elif not file or not Path(file).is_file():
        result["warning"] = f"The renderer reported success but wrote no file at {output}."
    elif _all_black(file):
        result["warning"] = ("Every pixel of the picture is black: nothing lights what this camera sees, or the renderer "
                             "stopped on an error, which it writes to its log or message window.")
    if limit and result.get("status") == "rendered" and result.get("seconds", 0) > limit + 1:
        notes.append(f"The render was told to stop after {limit:g} s, but this renderer went on to the end.")
    changed = outcome.context.get("changed")
    if changed:
        names = sorted(os.path.basename(path) for path in changed)
        notes.append(f"{', '.join(names[:6])}{f' and {len(names) - 6} more' if len(names) > 6 else ''} changed on disk "
                     "since the renderer read them; this render read them again.")
    if notes:
        result["note"] = " ".join(notes)
    return result
