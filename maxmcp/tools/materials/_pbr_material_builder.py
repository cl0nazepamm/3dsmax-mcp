"""Shared PBR material builder used by palette_laydown and smart_import.

Emits MAXScript text that creates one renderer-specific PBR material per texture
group (output of material_detection._group_texture_files_for_pbr). The module
exposes three composable primitives:

  * pbr_helpers_preamble_lines() — top-level fn declarations
  * pbr_renderer_setup_lines() — renderer-specific shared setup (OSL paths, etc.)
  * pbr_per_group_lines() — the inner body that builds ONE material into mat_var

Callers wrap pbr_per_group_lines output in try/catch and append their own
finalize logic (Material Editor slot placement, scene-node assignment, …).
"""

from __future__ import annotations

from pathlib import Path

from ...core.maxscript import safe_string

from ._material_detection import _COLOR_CHANNELS
from ._fstorm_material_builder import fstorm_group_lines, fstorm_setup_lines
from ._material_shell import (
    UBER_OUT_B as _UBER_OUT_B,
    UBER_OUT_G as _UBER_OUT_G,
    UBER_OUT_R as _UBER_OUT_R,
)


# Octane Channel_picker.colorChannel values for ORM split (R/G/B)
_OCTANE_CH_R = 0
_OCTANE_CH_G = 1
_OCTANE_CH_B = 2


# Renderer wiring configs and slot mappings
_PBR_SLOT_CANDIDATES: dict[str, dict[str, list[str]]] = {
    "corona": {
        "diffuse": ["baseTexmap"], "ao": ["baseTexmap"],
        "roughness": ["baseRoughnessTexmap"], "glossiness": ["baseRoughnessTexmap"],
        "metallic": ["metalnessTexmap"], "normal": ["baseBumpTexmap"],
        "bump": ["baseBumpTexmap"], "displacement": ["displacementTexmap"],
        "opacity": ["opacityTexmap"], "emission": ["selfIllumTexmap"],
        "translucency": ["translucencyColorTexmap"],
    },
    # OpenPBR_Material slot names as 3ds Max 2027 publishes them, each followed by the
    # PhysicalMaterial slot mcp_createOpenPbrPreferred falls back to. Normals go through a
    # Normal_Bump in bump_map, as Autodesk's own OpenPBR <-> UsdPreviewSurface mapping does
    # (USD for 3ds Max, default.material_conversion). No translucency slot: OpenPBR's
    # transmission is see-through glass, and its weight is 0, so wiring a translucency map
    # to transmission_color_map did nothing while reporting the channel as wired.
    "openpbr": {
        "diffuse":      ["base_color_map"],
        "ao":           ["base_color_map"],
        "roughness":    ["specular_roughness_map", "roughness_map"],
        "glossiness":   ["specular_roughness_map", "roughness_map"],
        "metallic":     ["base_metalness_map", "metalness_map"],
        "normal":       ["bump_map"],
        "bump":         ["bump_map"],
        "displacement": ["displacement_map"],
        "opacity":      ["geometry_opacity_map", "cutout_map"],
        "emission":     ["emission_color_map", "emit_color_map"],
        "specular":     ["specular_color_map", "refl_color_map"],
    },
    "physical": {
        "diffuse":      ["base_color_map"],
        "ao":           ["base_color_map"],
        "roughness":    ["roughness_map"],
        "glossiness":   ["roughness_map"],
        "metallic":     ["metalness_map"],
        "normal":       ["bump_map"],
        "bump":         ["bump_map"],
        "displacement": ["displacement_map"],
        "opacity":      ["cutout_map"],
        # emit_color_map is the emission color; emission_map is its weight.
        "emission":     ["emit_color_map"],
        # No translucency: trans_color_map tints transparency, whose weight is 0, and
        # transparency_map is that weight, so neither slot shows a translucency map.
        "specular":     ["refl_color_map"],
    },
    # The same OpenPBR_Material (or its PhysicalMaterial fallback), fed by MaterialX OSL nodes.
    "materialx": {
        "diffuse":      ["base_color_map"],
        "ao":           ["base_color_map"],
        "roughness":    ["specular_roughness_map", "roughness_map"],
        "glossiness":   ["specular_roughness_map", "roughness_map"],
        "metallic":     ["base_metalness_map", "metalness_map"],
        "normal":       ["bump_map"],
        "bump":         ["bump_map"],
        "displacement": ["displacement_map"],
        "opacity":      ["geometry_opacity_map", "cutout_map"],
        "emission":     ["emission_color_map", "emit_color_map"],
        "specular":     ["specular_color_map", "refl_color_map"],
    },
    "arnold": {
        "diffuse":      ["base_color_shader"],
        "ao":           ["base_color_shader"],
        "roughness":    ["specular_roughness_shader"],
        "glossiness":   ["specular_roughness_shader"],
        "metallic":     ["metalness_shader"],
        "normal":       ["normal_shader"],
        "bump":         ["normal_shader"],
        "opacity":      ["opacity_shader"],
        "emission":     ["emission_color_shader"],
        "translucency": ["transmission_shader"],
        "specular":     ["specular_color_shader"],
    },
    "redshift": {
        "diffuse":      ["base_color_map"],
        "ao":           ["base_color_map"],
        "roughness":    ["refl_roughness_map"],
        "glossiness":   ["refl_roughness_map"],
        "metallic":     ["metalness_map"],
        "normal":       ["bump_input"],
        "bump":         ["bump_input"],
        "displacement": ["displacement_input"],
        "opacity":      ["opacity_color_map"],
        "emission":     ["emission_color_map"],
        "translucency": ["refr_color_map"],
        "specular":     ["refl_color_map"],
    },
    "vray": {
        "diffuse":      ["texmap_diffuse", "diffuse_texmap", "diffuseMap"],
        "ao":           ["texmap_diffuse", "diffuse_texmap", "diffuseMap"],
        # On VRayMtl with brdf_useRoughness=true, specular roughness uses texmap_reflectionGlossiness
        # (texmap_roughness is Diffuse Oren-Nayar roughness, not reflection roughness).
        "roughness":    ["texmap_reflectionGlossiness", "reflectionGlossiness_texmap", "reflection_glossiness_texmap"],
        "glossiness":   ["texmap_reflectionGlossiness", "reflectionGlossiness_texmap", "reflection_glossiness_texmap"],
        "metallic":     ["texmap_metalness", "metalness_texmap", "texmap_metallic", "metallic_texmap"],
        "normal":       ["texmap_bump", "bump_texmap", "bumpMap"],
        "bump":         ["texmap_bump", "bump_texmap", "bumpMap"],
        "displacement": ["texmap_displacement", "displacement_texmap", "displacementMap"],
        "opacity":      ["texmap_opacity", "opacity_texmap", "opacityMap"],
        "emission":     ["texmap_self_illumination", "selfIllumination_texmap", "self_illumination_texmap"],
        "translucency": ["texmap_translucent", "translucent_texmap", "texmap_translucency"],
        "specular":     ["texmap_reflection", "reflection_texmap", "reflectionMap"],
    },
    "octane_standard": {
        "diffuse":      ["baseColor_tex", "albedo_tex"],
        "ao":           ["baseColor_tex", "albedo_tex"],
        "roughness":    ["roughness_tex"],
        "glossiness":   ["roughness_tex"],
        "metallic":     ["metallic_tex"],
        "normal":       ["normal_tex"],
        "bump":         ["bump_tex"],
        "displacement": ["displacement"],
        "opacity":      ["opacity_tex"],
        "emission":     ["emissionColor_tex", "emission"],
        "translucency": ["transmissionColor_tex", "transmission_tex"],
        "specular":     ["specularColor_tex", "specular_tex"],
    },
    "octane_pbr": {
        "diffuse":      ["baseColor_tex"],
        "ao":           ["baseColor_tex"],
        "roughness":    ["roughness_tex"],
        "glossiness":   ["roughness_tex"],
        "metallic":     ["metallic_tex"],
        "normal":       ["normal_tex"],
        "bump":         ["bump_tex"],
        "displacement": ["displacement"],
        "opacity":      ["opacity_tex"],
        "emission":     ["emissionColor_tex", "emission"],
        "translucency": ["transmissionColor_tex"],
        "specular":     ["specularColor_tex", "specular_tex"],
    },
    "octane_universal": {
        "diffuse":      ["albedo_tex"],
        "ao":           ["albedo_tex"],
        "roughness":    ["roughness_tex"],
        "glossiness":   ["roughness_tex"],
        "metallic":     ["metallic_tex"],
        "normal":       ["normal_tex"],
        "bump":         ["bump_tex"],
        "displacement": ["displacement"],
        "opacity":      ["opacity_tex"],
        "emission":     ["emission"],
        "translucency": ["transmission_tex"],
        "specular":     ["specular_tex"],
    },
}


RENDERER_LABELS: dict[str, str] = {
    "openpbr": "OpenPBR-first",
    "materialx": "OpenPBR + MaterialX OSL",
    "physical": "PhysicalMaterial",
    "arnold": "Arnold ai_standard_surface",
    "redshift": "Redshift RS_Standard_Material",
    "vray": "V-Ray VRayMtl",
    "corona": "Corona CoronaPhysicalMtl",
    "fstorm": "FStorm (legacy)",
    "fstorm_pbr": "FStorm PBR (FStormPBR)",
    "octane_standard": "Octane Std Surface (Std_Surface_Mtl)",
    "octane_pbr": "Octane Open PBR Surface (Open_PBR_Surf__Mtl)",
    "octane_universal": "Octane Universal (Universal_material)",
}


# The plugin class each renderer's material is built from. openpbr and materialx are not
# here: they take the first OpenPBR class this 3ds Max has, or PhysicalMaterial.
RENDERER_CLASSES: dict[str, str] = {
    "arnold": "ai_standard_surface",
    "redshift": "RS_Standard_Material",
    "vray": "VRayMtl",
    "corona": "CoronaPhysicalMtl",
    "fstorm": "FStorm",
    "fstorm_pbr": "FStormPBR",
    "octane_standard": "Std_Surface_Mtl",
    "octane_pbr": "Open_PBR_Surf__Mtl",
    "octane_universal": "Universal_material",
}
# Renderers whose texture nodes are native Bitmaptextures, loaded through mcp_pbrBitmap so
# that data maps (roughness, metalness, normal, packed ORM ...) stay raw.
_BITMAPTEXTURE_RENDERERS = {"corona", "vray", "physical", "redshift", "openpbr"}
# Starts the message a script throws when that class is missing (see script_failure).
PLUGIN_MISSING = "PLUGIN_MISSING: "


def renderer_installed_lines(renderer: str) -> list[str]:
    """Refuse, before anything is built, a renderer whose material class this 3ds Max lacks.

    An unknown class name is undefined in MAXScript, so building with it fails later
    with "Call needs function or class, got: undefined", which names nothing.
    """
    class_name = RENDERER_CLASSES.get(renderer)
    if not class_name:
        return []
    message = safe_string(f"{PLUGIN_MISSING}{RENDERER_LABELS[renderer]} is not installed in this 3ds Max "
                          f"(no {class_name} class).")
    return [f'if not (isKindOf {class_name} MAXClass) do throw "{message}"']


def script_failure(message: str) -> tuple[str, str | None] | None:
    """(text, code) when a builder script's reply is its caught exception, else None."""
    for prefix in ("Error:", "smart_import error:"):
        if message.startswith(prefix):
            text = message[len(prefix):].strip()
            if text.startswith("-- Runtime error:"):
                text = text[len("-- Runtime error:"):].strip()
            if text.startswith(PLUGIN_MISSING):
                return text[len(PLUGIN_MISSING):], "PLUGIN_MISSING"
            return text, None
    return None


def _ms_path(p: Path) -> str:
    """Convert a Path to a MAXScript-safe forward-slash string."""
    return str(p).replace("\\", "/")


def _ms_name_array(values: list[str]) -> str:
    return "#(" + ", ".join(f'"{safe_string(v)}"' for v in values) + ")"


def groups_need_uberbitmap_osl(groups: list[dict], renderer: str) -> bool:
    """True when the legacy UberBitmap2 OSL helper is needed for ORM splits."""
    if renderer in {"materialx", "corona", "fstorm", "fstorm_pbr"} or renderer.startswith("octane"):
        return False
    return any("orm" in group["channels"] for group in groups)


def pbr_helpers_preamble_lines() -> list[str]:
    """MAXScript fn declarations used by every PBR material build."""
    return [
        "fn mcp_setFirstMap target propNames tex = (",
        "    for propName in propNames do (",
        "        try (setProperty target (propName as name) tex; return propName) catch ()",
        "    )",
        "    undefined",
        ")",
        "fn mcp_setFirstValue target propNames value = (",
        "    for propName in propNames do (",
        "        try (setProperty target (propName as name) value; return propName) catch ()",
        "    )",
        "    undefined",
        ")",
        "fn mcp_enableMapSlot target slotName = (",
        "    if slotName != undefined do (",
        '        try (setProperty target ((slotName + "_on") as name) true) catch ()',
        '        try (setProperty target ((slotName + "_enable") as name) true) catch ()',
        '        try (',
        '            local s = slotName as string',
        '            if matchPattern s pattern:"*_tex" do (',
        '                local prefix = substring s 1 (s.count - 4)',
        '                setProperty target ((prefix + "_input_type") as name) 2',
        '            )',
        '        ) catch ()',
        "    )",
        ")",
        "fn mcp_createOpenPbrPreferred matName = (",
        "    local m = undefined",
        "    try (m = OpenPBRMaterial name:matName) catch ()",
        "    if m == undefined do try (m = OpenPBR_Material name:matName) catch ()",
        "    if m == undefined do try (m = OpenPBR_Mtl name:matName) catch ()",
        "    if m == undefined do try (m = PhysicalMaterial name:matName) catch ()",
        '    if m == undefined do throw "OpenPBRMaterial/OpenPBR_Material/OpenPBR_Mtl/PhysicalMaterial are unavailable"',
        "    m",
        ")",
    ]


def pbr_renderer_setup_lines(
    renderer: str,
    *,
    needs_uberbitmap_osl: bool,
) -> list[str]:
    """Renderer-specific top-level setup (OSL paths, MaterialX OSL helpers, …)."""
    lines: list[str] = renderer_installed_lines(renderer)
    if renderer in {"fstorm", "fstorm_pbr"}:
        return lines + fstorm_setup_lines()
    if renderer in _BITMAPTEXTURE_RENDERERS:
        lines.extend([
            "fn mcp_pbrBitmap path nodeName rawData = (",
            "    local b = undefined",
            "    local mode = try (ColorPipelineMgr.Mode) catch (#Gamma)",
            "    if rawData and (mode == #OCIO_Default or mode == #OCIO_Custom) then (",
            "        local rawSpace = undefined",
            "        for space in ColorPipelineMgr.GetFileIOColorSpaceList() where rawSpace == undefined do (",
            '            if findItem #("raw", "utility - raw") (toLower space) > 0 do rawSpace = space',
            "        )",
            '        if rawSpace == undefined do throw "Cannot identify a Raw input color space for data textures in this OCIO configuration"',
            "        b = openBitmap path colorSpace:rawSpace",
            '        if b == undefined do throw ("Could not read texture: " + path)',
            '        if b.colorSpaceStatus != #normal do throw ("Raw texture color space was not accepted: " + path)',
            "    ) else (",
            "        b = if rawData then openBitmap path gamma:1.0 else openBitmap path",
            "    )",
            '    if b == undefined do throw ("Could not read texture: " + path)',
            "    Bitmaptexture name:nodeName bitmap:b",
            ")",
        ])
    if renderer == "materialx":
        lines.extend([
            "fn mcp_materialXOslRoot = (",
            "    local roots = #(",
            '        "C:\\\\ProgramData\\\\Autodesk\\\\ApplicationPlugins\\\\USD for 3ds Max 2027\\\\Contents\\\\MaterialX_plugin\\\\Contents\\\\OSL\\\\MaterialX",',
            '        "C:\\\\ProgramData\\\\Autodesk\\\\ApplicationPlugins\\\\USD for 3ds Max 2026\\\\Contents\\\\MaterialX_plugin\\\\Contents\\\\OSL\\\\MaterialX",',
            '        "C:\\\\ProgramData\\\\Autodesk\\\\ApplicationPlugins\\\\USD for 3ds Max 2025\\\\Contents\\\\MaterialX_plugin\\\\Contents\\\\OSL\\\\MaterialX"',
            "    )",
            '    for root in roots where doesFileExist (root + "\\\\tiledimage_color3.osl") do return root',
            '    throw "USD MaterialX OSL nodes are unavailable. Expected tiledimage_color3.osl under ProgramData Autodesk ApplicationPlugins."',
            ")",
            "fn mcp_materialXOslPath fileName = (",
            "    local path = (mcp_materialXOslRoot()) + \"\\\\\" + fileName",
            '    if not (doesFileExist path) do throw ("MaterialX OSL file is unavailable: " + path)',
            "    path",
            ")",
            "fn mcp_makeMaterialXOslMap fileName nodeName = (",
            "    local m = OSLMap()",
            "    m.name = nodeName",
            "    m.OSLPath = mcp_materialXOslPath fileName",
            "    m.OSLAutoUpdate = true",
            "    m",
            ")",
        ])
    if needs_uberbitmap_osl:
        lines.append('local oslPath = (getDir #maxRoot) + "OSL\\\\UberBitmap2.osl"')
    return lines


def pbr_per_group_lines(
    group: dict,
    *,
    idx: int,
    mat_var: str,
    mat_name: str,
    renderer: str,
    include_displacement: bool,
) -> list[str]:
    """Inner-body lines (4-space pre-indented) that build ONE PBR material into ``mat_var``.

    The caller wraps these lines in ``try (...) catch (...)`` and appends finalize
    logic. The block defines locals ``channelList`` and ``skippedList`` for the
    caller to embed in summary messages.
    """
    if renderer in {"fstorm", "fstorm_pbr"}:
        return fstorm_group_lines(group, idx=idx, mat_var=mat_var, mat_name=mat_name,
                                  renderer=renderer, include_displacement=include_displacement)
    is_octane = renderer.startswith("octane")
    channels: dict[str, Path] = group["channels"]
    lines: list[str] = []

    if renderer in {"openpbr", "materialx"}:
        lines.append(f'    local {mat_var} = mcp_createOpenPbrPreferred "{mat_name}"')
    elif renderer == "physical":
        lines.append(f'    local {mat_var} = PhysicalMaterial name:"{mat_name}"')
    elif renderer == "arnold":
        lines.append(f'    local {mat_var} = ai_standard_surface name:"{mat_name}"')
    elif renderer == "redshift":
        lines.append(f'    local {mat_var} = RS_Standard_Material name:"{mat_name}"')
    elif renderer == "corona":
        lines.append(f'    local {mat_var} = CoronaPhysicalMtl name:"{mat_name}"')
        # Corona inherits this preference from System Settings; do not inherit
        # a user's glossiness default for roughness texture imports.
        lines.append(f"    {mat_var}.roughnessMode = 0")
    elif renderer == "octane_standard":
        lines.append(f'    local {mat_var} = Std_Surface_Mtl name:"{mat_name}"')
    elif renderer == "octane_pbr":
        lines.append(f'    local {mat_var} = Open_PBR_Surf__Mtl name:"{mat_name}"')
    elif renderer == "octane_universal":
        lines.append(f'    local {mat_var} = Universal_material name:"{mat_name}"')
    else:
        lines.append(f'    local {mat_var} = VRayMtl name:"{mat_name}"')
        lines.append(f"    try ({mat_var}.brdf_useRoughness = true) catch ()")

    lines.extend([
        "    local channelList = \"\"",
        "    local skippedList = \"\"",
        f'    local specDefault = mcp_setFirstValue {mat_var} #("specular_color", "specularColor", "specular", "refl_color", "reflection") (color 255 255 255)',
    ])

    map_vars: dict[str, str] = {}

    def add_wire(slot_var: str, channel_label: str, tex_var: str, candidates: list[str]) -> None:
        if renderer == "corona":
            slot = candidates[0]
            lines.extend([
                f"    {mat_var}.{slot} = {tex_var}",
                f"    {mat_var}.{slot}On = true",
                f'    if {mat_var}.{slot} != {tex_var} do throw "Corona map assignment did not persist: {slot}"',
                f'    channelList += "{channel_label}->{slot}, "',
            ])
            return
        lines.extend([
            f"    local {slot_var} = mcp_setFirstMap {mat_var} {_ms_name_array(candidates)} {tex_var}",
            f"    mcp_enableMapSlot {mat_var} {slot_var}",
            f'    if {slot_var} != undefined then channelList += "{channel_label}->" + {slot_var} + ", " else skippedList += "{channel_label}, "',
        ])

    def add_bitmap(var: str, channel: str, fpath: Path) -> None:
        path_literal = safe_string(_ms_path(fpath))
        tex_name = safe_string(fpath.stem)
        if renderer == "materialx":
            is_color = channel in _COLOR_CHANNELS
            file_name = "tiledimage_vector3.osl" if channel == "normal" else (
                "tiledimage_color3.osl" if is_color else "tiledimage_float.osl"
            )
            colorspace = "srgb_texture" if is_color else ""
            lines.extend([
                f'    local {var} = mcp_makeMaterialXOslMap "{file_name}" "{tex_name}"',
                f'    {var}.file = @"{path_literal}"',
                f'    {var}.file_colorspace = "{colorspace}"',
            ])
            if channel == "normal":
                lines.append(f"    {var}.default1 = [0.5, 0.5, 1.0]")
        elif renderer == "arnold":
            color_space = "sRGB" if channel in _COLOR_CHANNELS else "Raw"
            lines.append(f'    local {var} = ai_image name:"{tex_name}" filename:@"{path_literal}" color_space:"{color_space}"')
        elif is_octane:
            # Leave colorSpace at Octane's default (_OctaneBuildIn_LINEAR_sRGB).
            # Other strings like "sRGB" or "_OctaneBuildIn_LINEAR" fall through to
            # OCIO lookup and error when no OCIO config is loaded. The material's
            # slot semantics (basecolor vs roughness vs metallic) drive how Octane
            # interprets the texture data, not this string.
            lines.append(f'    local {var} = Image_MTX()')
            lines.append(f'    {var}.name = "{tex_name}"')
            lines.append(f'    {var}.filename = @"{path_literal}"')
        else:
            # Corona, V-Ray, Physical, Redshift and OpenPBR read a native Bitmaptexture.
            # Color inputs keep Max's input color policy; scalar and normal inputs, packed
            # channel maps included, are raw data. A plain Bitmaptexture of an 8-bit file
            # loads as sRGB with gamma 2.2 (measured on 3ds Max 2027), which bends normals
            # and shifts roughness and metalness.
            raw = "true" if channel not in _COLOR_CHANNELS else "false"
            lines.append(f'    local {var} = mcp_pbrBitmap @"{path_literal}" "{tex_name}" {raw}')

    def add_orm_split(prefix: str, fpath: Path) -> dict[str, str]:
        path_literal = safe_string(_ms_path(fpath))
        tex_name = safe_string(fpath.stem)
        uber = f"{prefix}_orm"
        out_r = f"{prefix}_orm_r"
        out_g = f"{prefix}_orm_g"
        out_b = f"{prefix}_orm_b"
        if renderer == "corona":
            add_bitmap(uber, "orm", fpath)
            # ColorCorrection's custom channel routing extracts data without
            # an OSL loader or a renderer-dependent channel-picker plugin.
            for var, channel in ((out_r, 0), (out_g, 1), (out_b, 2)):
                lines.extend([
                    f'    local {var} = ColorCorrection name:"{tex_name}_channel_{channel}"',
                    f"    {var}.map = {uber}",
                    f"    {var}.rewireMode = 3",
                    f"    {var}.rewireR = {channel}",
                    f"    {var}.rewireG = {channel}",
                    f"    {var}.rewireB = {channel}",
                ])
            return {"ao": out_r, "roughness": out_g, "metallic": out_b}
        if renderer == "materialx":
            lines.extend([
                f'    local {uber} = mcp_makeMaterialXOslMap "tiledimage_color3.osl" "{tex_name}"',
                f'    {uber}.file = @"{path_literal}"',
                f'    {uber}.file_colorspace = ""',
                f'    local {out_r} = mcp_makeMaterialXOslMap "extract_color3.osl" "{tex_name}_AO_R"',
                f"    {out_r}.In_map = {uber}",
                f"    {out_r}.index = 0",
                f'    local {out_g} = mcp_makeMaterialXOslMap "extract_color3.osl" "{tex_name}_Roughness_G"',
                f"    {out_g}.In_map = {uber}",
                f"    {out_g}.index = 1",
                f'    local {out_b} = mcp_makeMaterialXOslMap "extract_color3.osl" "{tex_name}_Metallic_B"',
                f"    {out_b}.In_map = {uber}",
                f"    {out_b}.index = 2",
            ])
            return {"ao": out_r, "roughness": out_g, "metallic": out_b}
        if is_octane:
            lines.extend([
                f'    local {uber} = Image_MTX()',
                f'    {uber}.name = "{tex_name}"',
                f'    {uber}.filename = @"{path_literal}"',
                f'    local {out_r} = Channel_picker()',
                f'    {out_r}.name = "{tex_name}_AO_R"',
                f'    {out_r}.texture_tex = {uber}',
                f'    {out_r}.texture_input_type = 2',
                f'    {out_r}.colorChannel = {_OCTANE_CH_R}',
                f'    local {out_g} = Channel_picker()',
                f'    {out_g}.name = "{tex_name}_Rough_G"',
                f'    {out_g}.texture_tex = {uber}',
                f'    {out_g}.texture_input_type = 2',
                f'    {out_g}.colorChannel = {_OCTANE_CH_G}',
                f'    local {out_b} = Channel_picker()',
                f'    {out_b}.name = "{tex_name}_Metal_B"',
                f'    {out_b}.texture_tex = {uber}',
                f'    {out_b}.texture_input_type = 2',
                f'    {out_b}.colorChannel = {_OCTANE_CH_B}',
            ])
            return {"ao": out_r, "roughness": out_g, "metallic": out_b}
        lines.extend([
            f"    local {uber} = OSLMap()",
            f'    {uber}.name = "{tex_name}"',
            f"    {uber}.OSLPath = oslPath",
            f"    {uber}.OSLAutoUpdate = true",
            f'    {uber}.filename = @"{path_literal}"',
            # UberBitmap2 defaults to "auto", which reads an 8-bit file as sRGB; ORM is data.
            f'    {uber}.filename_colorspace = "Raw"',
            f"    local {out_r} = MultiOutputChannelTexmapToTexmap()",
            f"    {out_r}.sourceMap = {uber}",
            f"    {out_r}.outputChannelIndex = {_UBER_OUT_R}",
            f"    local {out_g} = MultiOutputChannelTexmapToTexmap()",
            f"    {out_g}.sourceMap = {uber}",
            f"    {out_g}.outputChannelIndex = {_UBER_OUT_G}",
            f"    local {out_b} = MultiOutputChannelTexmapToTexmap()",
            f"    {out_b}.sourceMap = {uber}",
            f"    {out_b}.outputChannelIndex = {_UBER_OUT_B}",
        ])
        return {"ao": out_r, "roughness": out_g, "metallic": out_b}

    for channel, fpath in channels.items():
        if channel == "orm":
            for split_channel, split_var in add_orm_split(f"g{idx}", fpath).items():
                map_vars.setdefault(split_channel, split_var)
        else:
            var = f"g{idx}_{channel}"
            add_bitmap(var, channel, fpath)
            map_vars[channel] = var

    ao_var = map_vars.get("ao")
    slots = _PBR_SLOT_CANDIDATES[renderer]

    if "diffuse" in map_vars:
        diffuse_var = map_vars["diffuse"]
        if ao_var:
            if renderer == "materialx":
                comp_var = f"g{idx}_diffuse_ao"
                lines.extend([
                    f'    local {comp_var} = mcp_makeMaterialXOslMap "multiply_color3FA.osl" "Diffuse_AO"',
                    f"    {comp_var}.in1_map = {diffuse_var}",
                    f"    {comp_var}.in2_map = {ao_var}",
                ])
            elif renderer == "arnold":
                comp_var = f"g{idx}_diffuse_ao"
                lines.extend([
                    f'    local {comp_var} = ai_multiply name:"Diffuse_AO"',
                    f"    {comp_var}.input1_shader = {diffuse_var}",
                    f"    {comp_var}.input2_shader = {ao_var}",
                ])
            elif is_octane:
                # Multiply_MTX collapses color to greyscale regardless of
                # textureValueType. Multiply_texture preserves RGB.
                comp_var = f"g{idx}_diffuse_ao"
                lines.extend([
                    f'    local {comp_var} = Multiply_texture()',
                    f'    {comp_var}.name = "Diffuse_AO"',
                    f"    {comp_var}.texture1_tex = {diffuse_var}",
                    f"    {comp_var}.texture1_input_type = 2",
                    f"    {comp_var}.texture2_tex = {ao_var}",
                    f"    {comp_var}.texture2_input_type = 2",
                ])
            else:
                comp_var = f"g{idx}_diffuse_ao"
                lines.extend([
                    f"    local {comp_var} = CompositeTexturemap()",
                    f'    {comp_var}.name = "Diffuse_AO"',
                    f"    {comp_var}.mapList[1] = {diffuse_var}",
                    f"    {comp_var}.mapList[2] = {ao_var}",
                    f"    {comp_var}.blendMode[2] = 5",
                ])
            add_wire(f"slot_{idx}_diffuse", "diffuse(+ao)", comp_var, slots["diffuse"])
        else:
            add_wire(f"slot_{idx}_diffuse", "diffuse", diffuse_var, slots["diffuse"])
    elif "ao" in map_vars:
        lines.append('    skippedList += "ao(no diffuse), "')

    if "roughness" in map_vars:
        add_wire(f"slot_{idx}_roughness", "roughness", map_vars["roughness"], slots["roughness"])
    elif "glossiness" in map_vars:
        inv_var = f"g{idx}_gloss_to_rough"
        if renderer == "materialx":
            lines.extend([
                f'    local {inv_var} = mcp_makeMaterialXOslMap "invert_float.osl" "GlossToRough"',
                f"    {inv_var}.In_map = {map_vars['glossiness']}",
                f"    {inv_var}.amount = 1.0",
            ])
        elif is_octane:
            lines.extend([
                f'    local {inv_var} = Invert_MTX()',
                f'    {inv_var}.name = "GlossToRough"',
                f"    {inv_var}.input_tex = {map_vars['glossiness']}",
                f"    {inv_var}.input_input_type = 2",
            ])
        else:
            lines.extend([
                f'    local {inv_var} = Output name:"GlossToRough"',
                f"    {inv_var}.map1 = {map_vars['glossiness']}",
                f"    {inv_var}.output.invert = true",
            ])
        add_wire(f"slot_{idx}_glossiness", "glossiness(inverted)", inv_var, slots["glossiness"])
    elif "roughness" in map_vars:
        add_wire(f"slot_{idx}_roughness_orm", "roughness(orm)", map_vars["roughness"], slots["roughness"])

    if "metallic" in map_vars:
        add_wire(f"slot_{idx}_metallic", "metallic", map_vars["metallic"], slots["metallic"])

    if "normal" in map_vars:
        if renderer == "materialx":
            final_normal = f"g{idx}_normal_node"
            lines.extend([
                f'    local {final_normal} = mcp_makeMaterialXOslMap "normalmap.osl" "NormalMap"',
                f"    {final_normal}.In_map = {map_vars['normal']}",
                f'    {final_normal}.space = "tangent"',
                f"    {final_normal}.scale = 1.0",
            ])
        elif renderer == "arnold":
            normal_node = f"g{idx}_normal_node"
            final_normal = normal_node
            lines.extend([
                f'    local {normal_node} = ai_normal_map name:"NormalMap" input_shader:{map_vars["normal"]}',
            ])
            if "bump" in map_vars:
                bump_node = f"g{idx}_normal_bump_node"
                lines.extend([
                    f'    local {bump_node} = ai_bump2d name:"NormalBump"',
                    f"    {bump_node}.bump_map_shader = {map_vars['bump']}",
                    f"    {bump_node}.normal_shader = {normal_node}",
                ])
                final_normal = bump_node
        elif renderer == "redshift":
            final_normal = f"g{idx}_normal_node"
            lines.extend([
                f'    local {final_normal} = RS_BumpMap name:"NormalMap"',
                f"    {final_normal}.input_map = {map_vars['normal']}",
                f"    {final_normal}.inputType = 1",
            ])
        elif renderer == "vray":
            final_normal = f"g{idx}_normal_node"
            lines.extend([
                f'    local {final_normal} = VRayNormalMap name:"NormalMap"',
                f"    {final_normal}.normal_map = {map_vars['normal']}",
            ])
            if "bump" in map_vars:
                lines.append(f"    {final_normal}.bump_map = {map_vars['bump']}")
        elif renderer == "corona":
            final_normal = f"g{idx}_normal_node"
            lines.extend([
                f'    local {final_normal} = CoronaNormal name:"NormalMap"',
                f"    {final_normal}.normalMap = {map_vars['normal']}",
                f"    {final_normal}.addGamma = false",
            ])
            if "bump" in map_vars:
                lines.append(f"    {final_normal}.additionalBump = {map_vars['bump']}")
        elif is_octane:
            # Octane materials have both normal_tex and bump_tex slots; wire each directly.
            # Bump is wired below in its own block when also present.
            final_normal = map_vars['normal']
        else:
            final_normal = f"g{idx}_normal_node"
            lines.extend([
                f'    local {final_normal} = Normal_Bump name:"NormalBump"',
                f"    {final_normal}.normal_map = {map_vars['normal']}",
            ])
            if "bump" in map_vars:
                lines.append(f"    {final_normal}.bump_map = {map_vars['bump']}")
        add_wire(f"slot_{idx}_normal", "normal", final_normal, slots["normal"])
        if renderer in {"physical", "openpbr", "materialx"}:
            # PhysicalMaterial's bump_map_amt defaults to 0.3, which flattens a normal map to
            # 30%; OpenPBR_Material's is already 1.0.
            lines.append(f"    try ({mat_var}.bump_map_amt = 1.0) catch ()")
        if is_octane and "bump" in map_vars:
            add_wire(f"slot_{idx}_bump", "bump", map_vars["bump"], slots["bump"])
    elif "bump" in map_vars:
        if renderer == "materialx":
            height_node = f"g{idx}_height_to_normal"
            bump_node = f"g{idx}_bump_node"
            lines.extend([
                f'    local {height_node} = mcp_makeMaterialXOslMap "heighttonormal_vector3.osl" "BumpHeightToNormal"',
                f"    {height_node}.In_map = {map_vars['bump']}",
                f"    {height_node}.scale = 1.0",
                f'    local {bump_node} = mcp_makeMaterialXOslMap "normalmap.osl" "BumpNormalMap"',
                f"    {bump_node}.In_map = {height_node}",
                f'    {bump_node}.space = "tangent"',
                f"    {bump_node}.scale = 1.0",
            ])
        elif renderer == "arnold":
            bump_node = f"g{idx}_bump_node"
            lines.extend([
                f'    local {bump_node} = ai_bump2d name:"Bump"',
                f"    {bump_node}.bump_map_shader = {map_vars['bump']}",
            ])
        elif renderer == "redshift":
            bump_node = f"g{idx}_bump_node"
            lines.extend([
                f'    local {bump_node} = RS_BumpMap name:"Bump"',
                f"    {bump_node}.input_map = {map_vars['bump']}",
                f"    {bump_node}.inputType = 0",
            ])
        elif renderer in {"vray", "corona"}:
            bump_node = map_vars["bump"]
        elif is_octane:
            bump_node = map_vars["bump"]
        else:
            bump_node = f"g{idx}_bump_node"
            lines.extend([
                f'    local {bump_node} = Normal_Bump name:"Bump"',
                f"    {bump_node}.bump_map = {map_vars['bump']}",
            ])
        add_wire(f"slot_{idx}_bump", "bump", bump_node, slots["bump"])

    optional_channels = ("displacement", "opacity", "emission", "translucency", "specular")
    if not include_displacement:
        optional_channels = ("opacity", "emission", "translucency", "specular")

    for channel in optional_channels:
        if channel not in map_vars:
            continue
        candidates = slots.get(channel)
        if not candidates:
            lines.append(f'    skippedList += "{channel}, "')
            continue
        wire_var = map_vars[channel]
        if renderer == "corona" and channel == "emission":
            lines.append(f"    {mat_var}.selfIllumLevel = 1.0")
        if renderer in {"openpbr", "materialx"} and channel == "emission":
            # OpenPBR_Material's emission_weight defaults to 0, which hides emission_color_map.
            # Strength stays at emission_luminance; PhysicalMaterial's emission is already 1.
            lines.append(f'    mcp_setFirstValue {mat_var} #("emission_weight") 1.0')
        if renderer == "corona" and channel == "translucency":
            lines.extend([f"    {mat_var}.useThinMode = true", f"    {mat_var}.translucencyFraction = 0.5"])
        if channel == "displacement" and is_octane:
            # Octane's displacement slot rejects raw Image_MTX; wrap in Texture_displacement.
            td_var = f"g{idx}_disp_node"
            lines.extend([
                f'    local {td_var} = Texture_displacement()',
                f'    {td_var}.name = "Displacement"',
                f'    {td_var}.texture_tex = {wire_var}',
                f'    {td_var}.texture_input_type = 2',
            ])
            wire_var = td_var
        add_wire(f"slot_{idx}_{channel}", channel, wire_var, candidates)

    if "ior" in map_vars:
        lines.append('    skippedList += "ior(no map slot), "')

    return lines


def pbr_palette_maxscript(
    groups: list[dict],
    start_slot: int,
    open_editor: bool,
    material_prefix: str,
    renderer: str,
    include_displacement: bool = True,
    unmatched_count: int = 0,
    duplicate_count: int = 0,
    library_groups: list[dict] | None = None,
) -> str:
    """Generate MAXScript for one fully wired PBR material per texture set, placed in Material Editor slots."""
    renderer_label = RENDERER_LABELS[renderer]
    library_groups = library_groups or []

    lines = list(pbr_helpers_preamble_lines())
    lines.extend([
        "local loaded = #()",
        "local libraryLoaded = #()",
        "local classes = #()",
        "local errors = #()",
        "local skipped = #()",
        f"local slotIndex = {start_slot}",
    ])
    lines.extend(pbr_renderer_setup_lines(
        renderer,
        needs_uberbitmap_osl=groups_need_uberbitmap_osl(groups + library_groups, renderer),
    ))

    if open_editor:
        lines.extend([
            "try (MatEditor.mode = #basic) catch ()",
            "try (MatEditor.Open()) catch ()",
        ])

    for idx, group in enumerate(groups, start=1):
        mat_name = safe_string(f"{material_prefix}{group['name']}")
        mat_var = f"mat_{idx}"

        lines.append("try (")
        lines.extend(pbr_per_group_lines(
            group,
            idx=idx,
            mat_var=mat_var,
            mat_name=mat_name,
            renderer=renderer,
            include_displacement=include_displacement,
        ))
        lines.extend([
            f"    try (medit.PutMtlToMtlEditor {mat_var} slotIndex) catch (meditMaterials[slotIndex] = {mat_var})",
            "    try (medit.SetActiveMtlSlot slotIndex true) catch (activeMeditSlot = slotIndex)",
            f'    append loaded ((slotIndex as string) + ": " + {mat_var}.name + " [" + channelList + "]")',
            f'    if skippedList != "" do append skipped ({mat_var}.name + ": " + skippedList)',
            f"    appendIfUnique classes ((classOf {mat_var}) as string)",
            "    slotIndex += 1",
            f') catch (append errors ("{mat_name}: " + (getCurrentException())))',
        ])

    for idx, group in enumerate(library_groups, start=len(groups) + 1):
        mat_name = safe_string(f"{material_prefix}{group['name']}")
        mat_var = f"lib_{idx}"

        lines.append("try (")
        lines.extend(pbr_per_group_lines(
            group,
            idx=idx,
            mat_var=mat_var,
            mat_name=mat_name,
            renderer=renderer,
            include_displacement=include_displacement,
        ))
        lines.extend([
            f"    try (append currentMaterialLibrary {mat_var}) catch ()",
            f'    append libraryLoaded ("lib: " + {mat_var}.name + " [" + channelList + "]")',
            f'    if skippedList != "" do append skipped ({mat_var}.name + ": " + skippedList)',
            f"    appendIfUnique classes ((classOf {mat_var}) as string)",
            f') catch (append errors ("{mat_name}: " + (getCurrentException())))',
        ])

    lines.extend([
        f'local msg = "Loaded " + (loaded.count as string) + " grouped PBR material(s) into Material Editor slots using {renderer_label}"',
        'if skipped.count > 0 do msg += " | Skipped: " + (skipped as string)',
        'if loaded.count > 0 do msg += " [" + loaded[1] + " .. " + loaded[loaded.count] + "]"',
        'if libraryLoaded.count > 0 do msg += " | Library: " + (libraryLoaded.count as string) + " material(s)"',
        'if libraryLoaded.count > 0 do msg += " [" + libraryLoaded[1] + " .. " + libraryLoaded[libraryLoaded.count] + "]"',
        'if classes.count > 0 do msg += " | Classes: " + (classes as string)',
        f'if {unmatched_count} > 0 do msg += " | Unmatched image(s) skipped: {unmatched_count}"',
        f'if {duplicate_count} > 0 do msg += " | Duplicate channel file(s) skipped: {duplicate_count}"',
        'if errors.count > 0 do (',
        '    msg += " | Errors: "',
        '    for i = 1 to errors.count do (',
        '        if i > 1 do msg += "; "',
        '        msg += errors[i]',
        '    )',
        ')',
        "msg",
    ])
    return "(\n    " + "\n    ".join(lines) + "\n)"


def pbr_palette_maxscript_for_folder(
    folder: str,
    renderer: str = "openpbr",
    recursive: bool = False,
    start_slot: int = 1,
    max_slots: int = 24,
    open_editor: bool = True,
    material_prefix: str = "tex_",
    include_displacement: bool = True,
) -> str:
    """The script palette_laydown(slot_content="pbr_material") sends with its default
    sampling, for callers outside an MCP session (CloneTools' Texture Folder Palette):
    the same scan, channel detection, grouping and builder. Raises ValueError with the
    reason when there is nothing to build."""
    from ._material_detection import (
        _DEFAULT_CHANNEL_PATTERNS,
        _group_texture_files_for_pbr,
        scan_texture_files,
    )
    from ._palette_sampling import split_palette_and_library

    if renderer not in RENDERER_LABELS:
        raise ValueError(f"Unknown renderer {renderer!r}; use one of {sorted(RENDERER_LABELS)}")
    start_slot = max(1, min(24, int(start_slot)))
    max_slots = max(1, min(24 - start_slot + 1, int(max_slots)))
    files = scan_texture_files(folder, recursive)
    if not files:
        raise ValueError(f"No image files found in: {folder}")
    groups, unmatched, duplicates = _group_texture_files_for_pbr(files, _DEFAULT_CHANNEL_PATTERNS)
    if not groups:
        stems = [f.stem for f in files[:10]]
        raise ValueError(f"No texture sets matched any PBR channel pattern. File stems: {stems}")
    palette_groups, _ = split_palette_and_library(groups, max_slots=max_slots, overflow_mode="truncate")
    return pbr_palette_maxscript(
        palette_groups,
        start_slot,
        open_editor,
        material_prefix,
        renderer,
        include_displacement=include_displacement,
        unmatched_count=len(unmatched),
        duplicate_count=len(duplicates),
    )
