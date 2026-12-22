"""smart_import: sdk.smart_import as a tool, for clients that call tools directly."""

from __future__ import annotations

import re
import sys
from typing import Any

from ...core.sdk_values import plain_report, sdk_error
from ...server import mcp

_TIMEOUT_S = 1800.0


@mcp.tool()
def smart_import(
    path: str,
    texture_folder: str = "",
    recursive: bool = True,
    grid_spacing: float | None = None,
    lod_filter: str = "lod0",
    name_pattern: str = "",
    exclude_pattern: str = "",
    material_class: str = "OpenPBR_Material",
    bindings: dict[str, str] | None = None,
    displacement: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import a 3D asset file, or every mesh file under a folder, with its materials built from its textures.

    Each material slot gets a material_class material from the texture set it belongs to: the
    maps it references plus the ones the format dropped (metalness, roughness or a packed ORM,
    normal, bump, opacity, height, emission), else a set its name matches, else its own colour,
    roughness and metalness. glTF, .max and USD files keep the materials they carry.

    path: .max .fbx .obj .glb .gltf .usd* .abc .dae .3ds .stl .ply .step ..., or a folder.
    texture_folder: where the textures are; beside the file when empty.
    grid_spacing lays the files out on an XY grid; None keeps their positions.
    lod_filter: lod0 skips *_LOD1 and up; all imports every one.
    name_pattern, exclude_pattern: globs on file names, comma-separated: "*wood*,oak_*".
    material_class: OpenPBR_Material, MaterialX, PhysicalMaterial, ai_standard_surface,
    RS_Standard_Material, VRayMtl, CoronaPhysicalMtl, FStorm, FStormPBR, Octane, or keep (the
    importer's own).
    bindings routes slots by material name: {"*_lens": "glass", "Body*": "camera_01_body",
    "Decal": "keep"}; a value is a texture set, glass, constant or keep.
    displacement also wires height maps, which are unscaled and can tear a mesh.
    dry_run lists each file's importer and texture sets and imports nothing.

    A file whose nodes are already in the scene is skipped. Returns imported (path, nodes,
    materials and how each was bound), skipped, failed, unused_texture_sets and warnings.

    Use when: an asset comes with textures. Not when: a file needs none (mx.import_file).
    """
    arguments: dict[str, Any] = dict(
        path=path, texture_folder=texture_folder or None, recursive=recursive, grid_spacing=grid_spacing,
        lod_filter=lod_filter, name_pattern=name_pattern, exclude_pattern=exclude_pattern,
        material_class=material_class or "OpenPBR_Material", bindings=bindings, displacement=displacement,
        dry_run=dry_run)
    sdk = sys.modules.get("_mx")
    if sdk is not None:
        try:
            return plain_report(sdk.smart_import(**arguments))
        except sdk.MaxError as exc:
            return sdk_error(sdk, exc)
    # From the server process: the same call, in a script inside 3ds Max.
    from ..system.python_api import _run_in_max

    reply, reason = _run_in_max(f"result = mx.tools.smart_import(**{arguments!r})", _TIMEOUT_S)
    if reply is None:
        return {"status": "error", "code": "UNSUPPORTED", "error": f"smart_import runs inside 3ds Max: {reason}"}
    if reply.get("status") == "error":
        # What the call in there raised, without the tool and the line of the script around it.
        text = re.sub(r"^\w+: smart_import: (\[\w+\] )?|\s*\(script line \d+\)$", "", str(reply.get("error", "")))
        return {"status": "error", "error": text, **({"code": reply["code"]} if "code" in reply else {})}
    return reply["result"]
