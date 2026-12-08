"""Structured tripback for material_class on texture import / laydown tools."""

from __future__ import annotations

from typing import Any

from ._pbr_material_builder import RENDERER_LABELS, script_failure

# One row per wired PBR renderer. ask_as = values users/agents can pass to material_class.
PBR_RENDERER_REGISTRY: list[dict[str, Any]] = [
    {
        "renderer": "openpbr",
        "label": RENDERER_LABELS["openpbr"],
        "max_class": "OpenPBR_Material",
        "ask_as": ["OpenPBR_Material", "OpenPBRMaterial", "OpenPBR_Mtl", "openpbr"],
        "default": True,
    },
    {
        "renderer": "physical",
        "label": RENDERER_LABELS["physical"],
        "max_class": "PhysicalMaterial",
        "ask_as": ["PhysicalMaterial", "physical"],
    },
    {
        "renderer": "arnold",
        "label": RENDERER_LABELS["arnold"],
        "max_class": "ai_standard_surface",
        "ask_as": ["ai_standard_surface", "arnold", "standard_surface"],
    },
    {
        "renderer": "redshift",
        "label": RENDERER_LABELS["redshift"],
        "max_class": "RS_Standard_Material",
        "ask_as": ["RS_Standard_Material", "redshift"],
    },
    {
        "renderer": "vray",
        "label": RENDERER_LABELS["vray"],
        "max_class": "VRayMtl",
        "ask_as": ["VRayMtl", "vray", "v-ray"],
    },
    {
        "renderer": "corona", "label": RENDERER_LABELS["corona"],
        "max_class": "CoronaPhysicalMtl",
        "ask_as": ["CoronaPhysicalMtl", "_CoronaPhysicalMtl", "corona", "corona_physical"],
    },
    {
        "renderer": "fstorm", "label": RENDERER_LABELS["fstorm"],
        "max_class": "FStorm", "ask_as": ["FStorm", "fstorm_legacy"],
    },
    {
        "renderer": "fstorm_pbr", "label": RENDERER_LABELS["fstorm_pbr"],
        "max_class": "FStormPBR", "ask_as": ["FStormPBR", "fstorm_pbr"],
    },
    {
        "renderer": "materialx",
        "label": RENDERER_LABELS["materialx"],
        "max_class": "OpenPBR_Material",
        "ask_as": ["MaterialX", "materialx", "mtlx"],
    },
    {
        "renderer": "octane_standard",
        "label": RENDERER_LABELS["octane_standard"],
        "max_class": "Std_Surface_Mtl",
        "ask_as": ["octane", "octane_standard", "Std_Surface_Mtl", "std_surface_mtl"],
    },
    {
        "renderer": "octane_pbr",
        "label": RENDERER_LABELS["octane_pbr"],
        "max_class": "Open_PBR_Surf__Mtl",
        "ask_as": ["octane_pbr", "Open_PBR_Surf__Mtl"],
    },
    {
        "renderer": "octane_universal",
        "label": RENDERER_LABELS["octane_universal"],
        "max_class": "Universal_material",
        "ask_as": ["octane_universal", "Universal_material"],
    },
]

_PBR_TOOLS = (
    "smart_import, palette_laydown(slot_content=material|pbr_material), create_material_from_textures"
)


def supported_pbr_renderer_keys() -> list[str]:
    return [entry["renderer"] for entry in PBR_RENDERER_REGISTRY]


def material_class_hint(
    *,
    tool: str | None = None,
    applies_to: str = _PBR_TOOLS,
) -> dict[str, Any]:
    renderers = list(PBR_RENDERER_REGISTRY)
    primary_ask_as = [entry["ask_as"][0] for entry in renderers]

    return {
        "param": "material_class",
        "applies_to": applies_to,
        "default": "OpenPBR_Material",
        "renderers": renderers,
        "supported_material_classes": primary_ask_as,
        "summary": (
            "OpenPBR (default), Physical, Arnold, Redshift, V-Ray, Corona, FStorm (legacy / PBR), MaterialX, "
            "Octane (standard / pbr / universal)"
        ),
    }


def unsupported_material_class_result(
    requested: str,
    *,
    tool: str | None = None,
) -> dict[str, Any]:
    hint = material_class_hint(tool=tool)
    return {
        "status": "error",
        "error": f"Unsupported material_class: {requested!r}",
        "material_class": requested,
        "hint": hint,
        "supported_material_classes": hint["supported_material_classes"],
    }


def nothing_to_do(message: str, code: str = "NOT_FOUND") -> dict[str, Any]:
    """A request that found nothing to work on: an error, not a message that reads as done."""
    return {"status": "error", "code": code, "error": message}


def wrap_material_tool_result(
    message: str,
    *,
    material_class: str,
    renderer: str,
    tool: str | None = None,
    include_hint: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    resolved_class = (material_class or "").strip() or "OpenPBR_Material"
    label = RENDERER_LABELS.get(renderer, renderer)
    failure = script_failure(message)
    if failure is not None:
        # The script's own catch answered: nothing was built, so this is not a result.
        text, code = failure
        error: dict[str, Any] = {"status": "error", "error": text, "material_class": resolved_class,
                                 "material_renderer": renderer}
        if code:
            error["code"] = code
            hint = material_class_hint(tool=tool)
            error["hint"] = hint
            error["supported_material_classes"] = hint["supported_material_classes"]
        return error
    payload: dict[str, Any] = {
        "message": message,
        "material_class": resolved_class,
        "material_renderer": renderer,
        "material_renderer_label": label,
        **extra,
    }
    if include_hint:
        hint = material_class_hint(tool=tool)
        payload["hint"] = hint
        payload["supported_material_classes"] = hint["supported_material_classes"]
    return payload
