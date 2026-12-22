"""mx file and time helpers: import, export, keyframes and undo."""

from __future__ import annotations

import os
from typing import Any, Mapping

from ._natural import Result, flat
from ._node import Node, to_node
from ._runtime import MaxToolError, _sdk_module, call, node_name

__all__ = ["import_file", "export", "keyframes", "keyframe", "undo"]


def import_file(path: Any, scale: float | None = None) -> list[Any]:
    """Bring a 3D file into the scene (FBX, OBJ, glTF, USD, STEP, ...) and return its new nodes.

    The importer's defaults, no dialogs. mx.smart_import(path) also builds the materials from the textures beside
    the file. scale resizes what came in, about the origin. Always adds nodes, also where the scene has some of
    the same names. 3ds Max clears its undo history on an import, so nothing before it can be undone.
    """
    path = os.path.abspath(os.fspath(path))
    if not os.path.isfile(path):
        raise MaxToolError("import_file", {"code": "NOT_FOUND", "message": f"no file {path}"})
    sdk = _sdk_module()
    if sdk is not None:
        nodes = sdk.import_file(path)
    else:
        from .objects import quoted

        fbx = path.lower().endswith(".fbx")  # its default updates nodes of the same names
        handles = call("execute_maxscript", code=(
            "(local had = for n in objects collect (getHandleByAnim n)\n"
            + ('local mode = FBXImporterGetParam "Mode"\nFBXImporterSetParam "Mode" #create\n' if fbx else "")
            + f"local done = importFile {quoted(path)} #noPrompt\n"
            + ('FBXImporterSetParam "Mode" mode\n' if fbx else "")
            + "if not done do throw \"the importer refused the file\"\n"
            "local out = \"\"\nfor n in objects where findItem had (getHandleByAnim n) == 0 do "
            "out += (formattedPrint (getHandleByAnim n) format:\"d\") + \" \"\nout)"))
        nodes = [to_node(call("inspect_object", handle=int(handle))) for handle in str(handles).split()]
    if scale is not None and scale != 1:
        from .objects import _turn

        for node in nodes:
            if getattr(node, "parent", None) is None:
                node.pos = node.pos * scale
                _turn(node, None, scale)
    return nodes


# Extension -> the exporter that writes it best, where 3ds Max has several.
_EXPORTERS = {".glb": "GLTF_Export", ".gltf": "GLTF_Export"}
# Exporters that refuse selectedOnly and write the selection, whatever is asked.
_WRITES_SELECTION = {".stl"}


def export(path: Any, targets: Any = None) -> Any:
    """Write nodes to a file by its extension (.glb, .gltf, .fbx, .obj, .usd, .stl, .abc, ...) and report it.

    mx.export("C:/out/chair.glb", chair) writes the node and everything under it; without targets, the whole
    scene. .glb is what three.js and the web load; there use PhysicalMaterial, glTF or OpenPBR materials. The
    exporter's current settings, no dialogs. Returns {"path", "bytes", "nodes"}. Replaces an existing file.
    """
    from ..core.maxscript import node_by_name_expr
    from .objects import quoted

    path = os.path.abspath(os.fspath(path))
    extension = os.path.splitext(path)[1].lower()
    if not extension:
        raise ValueError("the path needs an extension, such as .glb or .fbx")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    nodes = flat([targets])
    before = os.stat(path).st_mtime_ns if os.path.exists(path) else None
    refs = ", ".join(
        node_by_name_expr(quoted(node_name(node))) if isinstance(node, str) or not node.handle
        else f"(getAnimByHandle {int(node.handle)})" for node in nodes)
    using = _EXPORTERS.get(extension)
    only = "false" if extension in _WRITES_SELECTION else "(all.count > 0)"
    everything = "all = geometry as array" if extension in _WRITES_SELECTION and not nodes else "()"
    call("execute_maxscript", code=f'''(
    local kept = selection as array, nodes = #({refs}), all = #()
    fn withChildren n out = (appendIfUnique out n; for c in n.children do withChildren c out)
    for n in nodes do withChildren n all
    {everything}
    try (
        if all.count > 0 do select all
        local writer = {f"(for c in exporterPlugin.classes where (c as string) == {quoted(using)} collect c)[1]" if using else "undefined"}
        local done = if writer != undefined then exportFile {quoted(path)} #noPrompt selectedOnly:{only} using:writer
            else exportFile {quoted(path)} #noPrompt selectedOnly:{only}
        clearSelection(); selectMore (for n in kept where isValidNode n collect n)
    ) catch (
        clearSelection(); selectMore (for n in kept where isValidNode n collect n)
        throw()
    )
    "done"
)''')
    if not os.path.exists(path) or os.stat(path).st_mtime_ns == before:
        raise MaxToolError("export", {"code": "FAILED", "message": (
            f"3ds Max wrote no file at {path}; is there an exporter for {extension}?")})
    return Result(path=path, bytes=os.path.getsize(path), nodes=[node_name(node) for node in nodes] or "all")


_TRACKS = {"pos": "pos", "position": "pos", "location": "pos", "rot": "rot", "rotation": "rot", "scale": "scale"}


def keyframes(target: Any, track: str, keys: Mapping[float, Any], tangent: str | None = None) -> Any:
    """Animate: mx.keyframes(ball, "pos", {0: (0, 0, 0), 15: (0, 0, 50), 30: (0, 0, 0)}).

    keys maps frame to value. track: pos, rot (degrees), scale, one axis of them ("pos.z"), or a parameter of the
    object ("radius"). tangent: smooth, linear, step, fast, slow or auto. Returns the track inside 3ds Max; its
    .keys, .move_keys and .loop do the rest.
    """
    if not isinstance(keys, Mapping):
        raise ValueError("keys is {frame: value}, such as {0: (0, 0, 0), 30: (0, 0, 50)}")
    head, _, axis = str(track).partition(".")
    path = _TRACKS.get(head.lower())
    from .placing import _node

    node = _node(target)
    if isinstance(node, Node):
        if path is None or axis or tangent:
            raise MaxToolError("keyframes", {"code": "UNSUPPORTED", "message": (
                "outside 3ds Max keyframes takes pos, rot or scale; mx.help('keyframe_tracks') has the rest")})
        for frame, value in keys.items():
            call("keyframe_tracks", action="set", names=[node.name], tracks={"rot": "rotation", "pos": "position"}.get(
                path, path), time=frame, value=[value] * 3 if isinstance(value, (int, float)) else list(value))
        return node
    out = node.track(path + (f".{axis}" if axis else "")) if path else node.params.track(track)
    for frame, value in keys.items():
        if path == "scale" and not axis and isinstance(value, (int, float)):
            value = (value,) * 3
        out.key(frame, tuple(value) if isinstance(value, list) else value, tangent=tangent)
    return out


keyframe = keyframes


def undo() -> Any:
    """Undo the last operation, as Ctrl+Z does.

    In a script inside 3ds Max, what the script did so far becomes a step of its own first, so this undoes that.
    To try something out and drop it, end the script with mx.rollback() instead.
    """
    return call("undo_last")
