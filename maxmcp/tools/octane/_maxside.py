"""3ds Max side of the Octane bridge: scene info, ORBX export, OCS export and animation sampling.

Talks to 3ds Max strictly through client.send_command(...) so every function behaves
identically whether invoked from the MCP server process or inside 3ds Max's Python.

Uses `python.import "builtins"` + `exec` (never `python.Execute`, which clears Max's
undo history unless given clearUndoBuffer:false).

OCS ctypes export and frame sampler adapted from PowerOCS (powerocs/maxside.py, commit a712e81).
"""

from __future__ import annotations

import array
import datetime
import json
import os
import re
import tempfile
import time
from typing import Any, Optional, Sequence

from ...core.maxscript import safe_string
from . import _bake as bake_mod
from . import _ocs as ocs_mod
from . import _runner as runner


class MaxOctaneError(RuntimeError):
    pass


def _run_max_python(client: Any, py_code: str, timeout: float = 300.0) -> Any:
    """Execute a Python snippet inside 3ds Max without clearing undo history.

    The snippet assigns its JSON-serializable output to `result` (or raises).
    """
    wrapper = (
        "import json as _json, traceback as _tb\n"
        "import pymxs as _pymxs\n"
        "_rt = _pymxs.runtime\n"
        "rt = _rt\n"
        "try:\n"
        "    _ns = {'rt': _rt, 'pymxs': _pymxs, 'result': None}\n"
        f"    exec({py_code!r}, _ns)\n"
        "    _payload = {'ok': True, 'result': _ns.get('result')}\n"
        "except Exception as _exc:\n"
        "    _payload = {'ok': False, 'error': str(_exc), 'type': type(_exc).__name__, "
        "'traceback': _tb.format_exc()}\n"
        "_rt.MCP_Octane_PyResult = _json.dumps(_payload, ensure_ascii=True, default=repr)\n"
    )
    ms_escaped = safe_string(f"exec({ascii(wrapper)}, {{}})")
    ms = f'''(
    global MCP_Octane_PyResult
    local _prev = MCP_Octane_PyResult
    local _reply = undefined
    MCP_Octane_PyResult = undefined
    try (
        local _py = python.import "builtins"
        _py.exec "{ms_escaped}" (_py.dict())
        _reply = MCP_Octane_PyResult
    ) catch (
        MCP_Octane_PyResult = _prev
        throw()
    )
    MCP_Octane_PyResult = _prev
    if classof _reply != String do throw "Octane Max-side Python returned no result."
    _reply
)'''
    resp = client.send_command(ms, cmd_type="maxscript", timeout=timeout)
    raw = resp.get("result")
    if not isinstance(raw, str):
        raise MaxOctaneError(f"Unexpected reply from 3ds Max: {raw!r}")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise MaxOctaneError(f"Invalid JSON from 3ds Max: {raw[:200]}") from exc
    if not payload.get("ok"):
        raise MaxOctaneError(str(payload.get("error") or "Max-side Python failed"))
    return payload.get("result")


def get_scene_info(client: Any) -> dict[str, Any]:
    """Read current Max scene metadata, renderer class and Octane viewport state."""
    code = r"""
info = {
    "max_file": str(rt.maxFilePath) + str(rt.maxFileName),
    "frame": float(rt.execute("currentTime.frame as float")),
    "fps": float(rt.frameRate),
    "ticks_per_frame": int(rt.ticksPerFrame),
    "anim_range": [int(rt.animationRange.start.frame), int(rt.animationRange.end.frame)],
    "units": {
        "type": str(rt.execute("units.SystemType as string")),
        "scale": float(rt.units.SystemScale),
    },
    "renderer": str(rt.classOf(rt.renderers.current)),
}
cam = rt.viewport.getCamera()
info["viewport_camera"] = str(cam.name) if cam is not None else None
try:
    info["octane_viewport"] = {
        "window": int(rt.OctaneMaxFPI.ViewportGetWindowState()),
        "render": int(rt.OctaneMaxFPI.ViewportGetRenderState()),
    }
except Exception:
    info["octane_viewport"] = None
result = info
"""
    return dict(_run_max_python(client, code, timeout=30.0))


def get_octane_viewport_state(client: Any) -> Optional[dict[str, int]]:
    """Return {window, render} from OctaneMaxFPI, or None if unavailable."""
    code = r"""
try:
    result = {
        "window": int(rt.OctaneMaxFPI.ViewportGetWindowState()),
        "render": int(rt.OctaneMaxFPI.ViewportGetRenderState()),
    }
except Exception:
    result = None
"""
    val = _run_max_python(client, code, timeout=15.0)
    return dict(val) if isinstance(val, dict) else None


def inspect_max_scene(client: Any) -> dict[str, Any]:
    """Read Max render settings, active camera, scene materials and visible lights in Octane coordinates."""
    from . import _xform as xform

    code = r"""
r = rt.renderers.current
r_cls = str(rt.classOf(r))

# Render target settings
rt_info = {
    "renderer": r_cls,
    "resolution": [int(rt.renderWidth), int(rt.renderHeight)],
    "kernel": None,
    "max_samples": None,
}
if hasattr(r, "kernel_kernelType"):
    k_map = {0: "directlighting", 1: "pathtracing", 2: "pmc", 3: "info", 4: "photontracing"}
    try:
        kt = int(r.kernel_kernelType)
        rt_info["kernel"] = k_map.get(kt, str(kt))
    except Exception:
        pass
elif hasattr(r, "kernelType"):
    k_map = {1: "directlighting", 2: "pathtracing", 3: "pmc", 4: "info", 5: "photontracing"}
    try:
        kt = int(r.kernelType)
        rt_info["kernel"] = k_map.get(kt, str(kt))
    except Exception:
        pass
for attr in ("kernel_maxSamples", "maxsamples", "maxSamples", "pathtrace_maxsamples", "directlight_maxsamples"):
    if hasattr(r, attr):
        try:
            rt_info["max_samples"] = int(getattr(r, attr))
            break
        except Exception:
            pass

# Camera (active viewport camera, else first scene camera)
cam = rt.viewport.getCamera()
if cam is None:
    for c in rt.cameras:
        if rt.superClassOf(c) == rt.camera:
            cam = c
            break
cam_info = None
if cam is not None:
    tm = cam.transform
    p = tm.row4
    if rt.isProperty(cam, rt.Name("target")) and cam.target is not None:
        tg = cam.target.pos
    else:
        dist = 100.0
        try:
            dist = float(cam.targetDistance)
        except Exception:
            pass
        tg = p - tm.row3 * dist
    up = tm.row2
    fov = None
    try:
        fov = float(cam.fov)
    except Exception:
        pass
    cam_info = {
        "name": str(cam.name),
        "class": str(rt.classOf(cam)),
        "pos_max": [float(p.x), float(p.y), float(p.z)],
        "target_max": [float(tg.x), float(tg.y), float(tg.z)],
        "up_max": [float(up.x), float(up.y), float(up.z)],
        "fov": fov,
    }

# Materials used in scene
def _color_rgb(val):
    if val is None:
        return None
    try:
        return [round(float(val.r) / 255.0, 4), round(float(val.g) / 255.0, 4), round(float(val.b) / 255.0, 4)]
    except Exception:
        return None

def _float_val(obj, names):
    for n in names:
        if hasattr(obj, n):
            try:
                return float(getattr(obj, n))
            except Exception:
                pass
    return None

def _color_val(obj, names):
    for n in names:
        if hasattr(obj, n):
            c = _color_rgb(getattr(obj, n))
            if c is not None:
                return c
    return None

mats = []
seen_mats = set()

def _walk_mat(m):
    if m is None:
        return
    cls_name = str(rt.classOf(m))
    # Recurse into Multi/Sub-Object and Blend/Composite/Shell containers
    if hasattr(m, "materialList"):
        try:
            for sub in m.materialList:
                _walk_mat(sub)
            return
        except Exception:
            pass
    mname = str(m.name)
    if mname in seen_mats:
        return
    seen_mats.add(mname)
    pins = {}
    alb = _color_val(m, ("albedo_color", "albedo", "base_color", "diffuse_color", "diffuse"))
    if alb is not None:
        pins["albedo"] = alb
        pins["diffuse"] = alb
    rough = _float_val(m, ("roughness", "roughness_value", "base_roughness"))
    if rough is not None:
        pins["roughness"] = rough
    met = _float_val(m, ("metallic", "metalness"))
    if met is not None:
        pins["metallic"] = met
    ior = _float_val(m, ("ior", "index", "index_of_refraction"))
    if ior is not None:
        pins["ior"] = ior
    op = _float_val(m, ("opacity", "opacity_value"))
    if op is not None:
        pins["opacity"] = op
    mats.append({"name": mname, "class": cls_name, "pins": pins})

for m in rt.sceneMaterials:
    _walk_mat(m)

# Visible lights
lights = []
for o in rt.lights:
    if o.isHidden or rt.classOf(o) == rt.Targetobject:
        continue
    tm = o.objectTransform
    p = tm.row4
    lgt = {
        "name": str(o.name),
        "class": str(rt.classOf(o)),
        "pos_max": [float(p.x), float(p.y), float(p.z)],
        "power": _float_val(o, ("power", "multiplier", "intensity")),
        "color": _color_val(o, ("color", "rgb", "lightColor")),
    }
    lights.append(lgt)

result = {
    "units": {
        "type": str(rt.execute("units.SystemType as string")),
        "scale": float(rt.units.SystemScale),
    },
    "render_target": rt_info,
    "camera": cam_info,
    "materials": mats,
    "lights": lights,
}
"""
    raw = dict(_run_max_python(client, code, timeout=30.0))
    scale = xform.meters_per_unit(raw["units"]["type"], raw["units"]["scale"])
    if raw.get("camera"):
        c = raw["camera"]
        c["position"] = [round(v, 5) for v in xform.point(c.pop("pos_max"), scale)]
        c["target"] = [round(v, 5) for v in xform.point(c.pop("target_max"), scale)]
        c["up"] = [round(v, 5) for v in xform.direction(c.pop("up_max"))]
    for lgt in raw.get("lights") or ():
        lgt["position"] = [round(v, 5) for v in xform.point(lgt.pop("pos_max"), scale)]
    return raw


def _safe_stem(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._-")
    return clean or "scene"


def resolve_export_target(
    scene_info: dict[str, Any],
    ext: str,
    path: Optional[str] = None,
    overwrite: bool = False,
    name: Optional[str] = None,
) -> tuple[str, str, str, list[str]]:
    """Choose a dialog-free (out_dir, stem, full_path, warnings) for export.

    `name` labels the file (and its folder) in place of the scene's own name; the export still
    lands beside the scene file, or in the temp folder for an unsaved scene.

    For ORBX, Octane Studio locks any loaded .orbx file on Windows, and Max's
    OrbxLocalExport pops a modal confirmation dialog if the target file exists
    and is locked. So we never hand OrbxLocalExport an existing or locked file:
      - overwrite=False (default): always pick a fresh non-existent name
        (<stem>.<ext>, then <stem>_0001.<ext>, <stem>_0002.<ext>, ...).
      - overwrite=True: remove the existing file first if unlocked; if locked
        by another process, fall back to the next free numbered filename and
        record a warning instead of triggering Max's modal dialog.
    """
    ext = "." + ext.lstrip(".")
    warnings: list[str] = []
    max_file = scene_info.get("max_file") or ""
    if name:
        default_stem = _safe_stem(name)
    else:
        default_stem = _safe_stem(os.path.splitext(os.path.basename(max_file))[0]) if max_file else "scene"

    if path:
        abs_path = os.path.abspath(path)
        if abs_path.lower().endswith(ext.lower()):
            out_dir = os.path.dirname(abs_path)
            stem = _safe_stem(os.path.splitext(os.path.basename(abs_path))[0])
        else:
            out_dir = abs_path
            stem = default_stem
    else:
        if max_file:
            out_dir = os.path.join(os.path.dirname(os.path.abspath(max_file)), f"{default_stem}_octane")
        else:
            out_dir = os.path.join(tempfile.gettempdir(), "3dsmax-mcp", "octane_exports")
        stem = default_stem

    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        raise MaxOctaneError(f"Cannot create the export folder {out_dir}: {exc}") from exc
    candidate = os.path.join(out_dir, stem + ext)

    if os.path.exists(candidate):
        if overwrite:
            try:
                os.remove(candidate)
            except OSError:
                warnings.append(
                    f"{os.path.basename(candidate)} is locked by another process; exporting to a new numbered file instead"
                )
        if os.path.exists(candidate):
            for idx in range(1, 10000):
                numbered = f"{stem}_{idx:04d}"
                cand = os.path.join(out_dir, numbered + ext)
                if not os.path.exists(cand):
                    stem = numbered
                    candidate = cand
                    break
            else:
                raise MaxOctaneError(f"Could not find a free export filename under {out_dir}")

    return out_dir, stem, candidate, warnings


def export_orbx(
    client: Any,
    path: Optional[str] = None,
    frames: Any = None,
    overwrite: bool = False,
    keep_abc: bool = False,
    nodes: Any = None,
    layers: Any = None,
    name: Optional[str] = None,
    include_children: bool = True,
    include_lights: Optional[bool] = None,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Export the current 3ds Max scene (or selected nodes/layers) via Octane's OrbxLocalExport().

    Works without opening the Octane viewport. Temporarily configures the renderer's
    exporter_* properties (and hides non-selected geometry when nodes/layers are given)
    under undo off, and restores everything in finally:.
    """
    info = get_scene_info(client)
    out_dir, stem, out_path, warnings = resolve_export_target(info, ".orbx", path=path, overwrite=overwrite, name=name)

    frame_list: Optional[list[int]] = None
    use_anim = False
    start_frame = float(info["frame"])
    end_frame = float(info["frame"])
    if frames is not None:
        frame_list = runner.expand_frames(frames)
        start_frame = float(min(frame_list))
        end_frame = float(max(frame_list))
        use_anim = len(frame_list) > 1 or start_frame != float(info["frame"])

    # Normalize node/layer filters
    use_selected = False
    node_patterns: list[str] = []
    node_handles: list[int] = []
    if nodes is not None:
        if isinstance(nodes, str):
            if nodes.strip().lower() in ("selected", "selection"):
                use_selected = True
            else:
                node_patterns.append(nodes)
        elif isinstance(nodes, (list, tuple, set)):
            for item in nodes:
                if isinstance(item, str):
                    if item.strip().lower() in ("selected", "selection"):
                        use_selected = True
                    else:
                        node_patterns.append(item)
                elif isinstance(item, int) and not isinstance(item, bool):
                    node_handles.append(item)
                elif hasattr(item, "handle"):
                    node_handles.append(int(item.handle))
                elif hasattr(item, "name"):
                    node_patterns.append(str(item.name))
        elif hasattr(nodes, "handle"):
            node_handles.append(int(nodes.handle))
        elif hasattr(nodes, "name"):
            node_patterns.append(str(nodes.name))

    layer_patterns: list[str] = []
    if layers is not None:
        if isinstance(layers, str):
            layer_patterns = [layers]
        else:
            layer_patterns = [str(l) for l in layers]

    filtering = use_selected or bool(node_patterns) or bool(node_handles) or bool(layer_patterns)
    keep_lights = (not filtering) if include_lights is None else bool(include_lights)

    tpf = int(info.get("ticks_per_frame") or 160)
    params = {
        "out_dir": out_dir,
        "stem": stem,
        "out_path": out_path,
        "use_anim": use_anim,
        "start_ticks": int(round(start_frame * tpf)),
        "end_ticks": int(round(end_frame * tpf)),
        "keep_abc": bool(keep_abc),
        "filtering": filtering,
        "use_selected": use_selected,
        "node_patterns": node_patterns,
        "node_handles": node_handles,
        "layer_patterns": layer_patterns,
        "include_children": bool(include_children),
        "keep_lights": keep_lights,
    }

    code = f"""
import fnmatch, os, time
params = {params!r}
r = rt.renderers.current
r_cls = str(rt.classOf(r))
if not hasattr(r, "exporter_path") or not hasattr(r, "exporter_shortname"):
    raise RuntimeError(
        f"Current renderer is {{r_cls}}, not OctaneRender. Switch the renderer to Octane before exporting ORBX."
    )

# Build selective isolation set if nodes/layers filter was requested
hidden_backup = []
matched_names = []
if params["filtering"]:
    keep_handles = set()
    all_objs = list(rt.objects)

    def _add_with_children(obj):
        h = int(obj.inode.handle)
        if h in keep_handles:
            return
        keep_handles.add(h)
        if params["include_children"]:
            try:
                for ch in obj.children:
                    _add_with_children(ch)
            except Exception:
                pass

    if params["use_selected"]:
        for o in rt.selection:
            _add_with_children(o)
    for h in params["node_handles"]:
        try:
            o = rt.getAnimByHandle(h)
            if o is not None:
                _add_with_children(o)
        except Exception:
            pass
    if params["node_patterns"]:
        pats = [p.lower() for p in params["node_patterns"]]
        for o in all_objs:
            oname = str(o.name).lower()
            if any(fnmatch.fnmatchcase(oname, pat) for pat in pats):
                _add_with_children(o)
    if params["layer_patterns"]:
        lpats = [p.lower() for p in params["layer_patterns"]]
        for o in all_objs:
            try:
                lname = str(o.layer.name).lower()
            except Exception:
                lname = ""
            if any(fnmatch.fnmatchcase(lname, pat) for pat in lpats):
                _add_with_children(o)

    # Check that at least one visible geometry/shape (or light if keep_lights) matched
    for o in all_objs:
        h = int(o.inode.handle)
        if h in keep_handles and (not o.isHidden) and rt.superClassOf(o) in (rt.GeometryClass, rt.shape):
            matched_names.append(str(o.name))
    if not matched_names:
        raise RuntimeError(
            "No visible geometry matched the requested nodes/layers filter; nothing exported."
        )

saved = {{}}
for prop in (
    "exporter_pathType",
    "exporter_path",
    "exporter_shortname",
    "exporter_useAnimation",
    "exporter_startTime",
    "exporter_endTime",
    "OSS_Exporter_EnableABC",
):
    if hasattr(r, prop):
        saved[prop] = getattr(r, prop)

try:
    if params["filtering"]:
        with pymxs.undo(False):
            for o in all_objs:
                if o.isHidden:
                    continue
                sc = rt.superClassOf(o)
                if sc == rt.camera or rt.classOf(o) == rt.Targetobject:
                    continue
                if sc == rt.light and params["keep_lights"]:
                    continue
                if sc in (rt.GeometryClass, rt.shape, rt.light) and int(o.inode.handle) not in keep_handles:
                    hidden_backup.append((o, bool(o.isNodeHidden)))
                    o.isNodeHidden = True

    r.exporter_pathType = 0
    r.exporter_path = params["out_dir"]
    r.exporter_shortname = params["stem"]
    r.exporter_useAnimation = bool(params["use_anim"])
    if params["use_anim"]:
        r.exporter_startTime = int(params["start_ticks"])
        r.exporter_endTime = int(params["end_ticks"])
    if hasattr(r, "OSS_Exporter_EnableABC"):
        r.OSS_Exporter_EnableABC = bool(params["keep_abc"])

    t0 = time.time()
    ret = rt.OctaneMaxFPI.OrbxLocalExport()
    elapsed = round(time.time() - t0, 2)
    status = int(rt.OctaneMaxFPI.orbxExportStatus)
    text_status = str(rt.OctaneMaxFPI.orbxExportTextStatus)
    cur_frame = int(rt.OctaneMaxFPI.orbxExportCurFrame)
    frame_count = int(rt.OctaneMaxFPI.orbxExportFrameCount)
finally:
    if hidden_backup:
        with pymxs.undo(False):
            for o, prev in hidden_backup:
                try:
                    o.isNodeHidden = prev
                except Exception:
                    pass
    for prop, val in saved.items():
        try:
            setattr(r, prop, val)
        except Exception:
            pass

out_path = params["out_path"]
if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
    raise RuntimeError(
        f"Octane ORBX export did not write {{out_path}} (status={{status}}: {{text_status}})"
    )

result = {{
    "path": out_path,
    "bytes": os.path.getsize(out_path),
    "seconds": elapsed,
    "status": status,
    "text_status": text_status,
    "cur_frame": cur_frame,
    "frame_count": frame_count,
    "ret": ret,
    "exported_nodes": matched_names[:50] if params["filtering"] else None,
    "exported_node_count": len(matched_names) if params["filtering"] else None,
    "resolution": [int(rt.renderWidth), int(rt.renderHeight)],
}}
"""
    res = dict(_run_max_python(client, code, timeout=timeout))
    manifest = {
        "method": "orbx",
        "orbx": res["path"],
        "max_file": info["max_file"],
        "frame": float(info["frame"]),
        "start_frame": start_frame,
        "frames": [int(round(start_frame)), int(round(end_frame))],
        "fps": float(info["fps"]),
        "units": info["units"],
        "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "seconds": res["seconds"],
        "filtered": filtering,
        "exported_node_count": res.get("exported_node_count"),
    }
    runner.write_json(res["path"] + ".json", manifest)
    res.update({
        "method": "orbx",
        "fps": float(info["fps"]),
        "start_frame": start_frame,
        "frames": [int(round(start_frame)), int(round(end_frame))],
        "scene_info": info,
        "warnings": warnings,
    })
    return res


# Writes, per frame: 12 floats per node (object transform rows), then 10 per
# camera (position, target, up, horizontal field of view).
_SAMPLE_MS = r"""
(
  global MCP_Octane_sampleNodes = for o in objects where (not o.isHidden) and (classOf o != Targetobject) and (findItem #(GeometryClass, shape, light) (superClassOf o) != 0) collect o
  global MCP_Octane_sampleCams = for c in cameras where (superClassOf c == camera) collect c
  local f = fopen MCP_Octane_samplePath "wb"
  for t in MCP_Octane_sampleFrames do at time t (
    for o in MCP_Octane_sampleNodes do (
      local tm = o.objectTransform
      for r = 1 to 4 do (local v = tm[r]; WriteFloat f v.x; WriteFloat f v.y; WriteFloat f v.z)
    )
    for c in MCP_Octane_sampleCams do (
      local tm = c.transform
      local p = tm.row4
      local tg = if (isProperty c #target) and c.target != undefined then c.target.pos else (p - tm.row3 * (try (c.targetDistance) catch (100.0)))
      local up = tm.row2
      WriteFloat f p.x; WriteFloat f p.y; WriteFloat f p.z
      WriteFloat f tg.x; WriteFloat f tg.y; WriteFloat f tg.z
      WriteFloat f up.x; WriteFloat f up.y; WriteFloat f up.z
      WriteFloat f c.fov
    )
  )
  fclose f
  local s = stringStream ""
  for o in MCP_Octane_sampleNodes do (
    local a = o.transform
    local b = o.objectTransform
    local moved = (distance a.row4 b.row4) > 0.0001 or (distance a.row1 b.row1) > 0.0001 or (distance a.row2 b.row2) > 0.0001
    format "N\t%\t%\t%\t%\n" o.inode.handle moved (superClassOf o) o.name to:s
  )
  for c in MCP_Octane_sampleCams do format "C\t%\tfalse\tcamera\t%\n" c.inode.handle c.name to:s
  MCP_Octane_sampleNodes = undefined
  MCP_Octane_sampleCams = undefined
  s as string
)
"""


def _static(rows: Sequence[Sequence[float]]) -> bool:
    first = rows[0]
    for row in rows[1:]:
        for a, b in zip(first, row):
            if abs(a - b) > 1e-6 * max(1.0, abs(a)):
                return False
    return True


def sample_frames(
    client: Any,
    frames: Sequence[int],
    match_frame: Optional[float] = None,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Sample visible geometry, shapes, lights and cameras over `frames` without moving the time slider."""
    info = get_scene_info(client)
    frame_floats = [float(f) for f in frames]
    if not frame_floats:
        raise MaxOctaneError("frames cannot be empty")
    m_frame = float(match_frame) if match_frame is not None else frame_floats[0]
    tmp_path = os.path.join(tempfile.gettempdir(), f"maxmcp_octane_sample_{os.getpid()}_{time.time_ns()}.f32")

    code = f"""
rt.MCP_Octane_samplePath = {tmp_path!r}
rt.MCP_Octane_sampleFrames = rt.Array(*{[m_frame] + frame_floats!r})
result = str(rt.execute({_SAMPLE_MS!r}))
"""
    try:
        listing = str(_run_max_python(client, code, timeout=timeout))
        raw = array.array("f")
        with open(tmp_path, "rb") as fh:
            raw.frombytes(fh.read())
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    nodes: list[dict[str, Any]] = []
    cams: list[dict[str, Any]] = []
    for line in listing.splitlines():
        if not line.strip():
            continue
        kind, handle, offset, superclass, name = line.split("\t", 4)
        entry: dict[str, Any] = {"name": name, "handle": int(handle), "class": superclass}
        if kind == "N":
            entry["pivot_offset"] = offset == "true"
            nodes.append(entry)
        else:
            cams.append(entry)

    per_frame = len(nodes) * 12 + len(cams) * 10
    n_rows = len(frame_floats) + 1
    if len(raw) != per_frame * n_rows:
        raise MaxOctaneError(f"sampler wrote {len(raw)} floats, expected {per_frame * n_rows}")

    def clean(values: Sequence[float]) -> list[float]:
        return [float("%.9g" % v) for v in values]

    for i, node in enumerate(nodes):
        rows = [clean(raw[r * per_frame + i * 12:r * per_frame + i * 12 + 12]) for r in range(n_rows)]
        node["match"] = rows[0]
        node["tm"] = None if _static(rows) else rows[1:]
    base = len(nodes) * 12
    for i, cam in enumerate(cams):
        rows = [clean(raw[r * per_frame + base + i * 10:r * per_frame + base + i * 10 + 10]) for r in range(n_rows)]
        cam["match"] = {"pos": rows[0][0:3], "target": rows[0][3:6], "up": rows[0][6:9], "fov": rows[0][9]}
        cam["pos"] = [r[0:3] for r in rows[1:]]
        cam["target"] = [r[3:6] for r in rows[1:]]
        cam["up"] = [r[6:9] for r in rows[1:]]
        cam["fov"] = [r[9] for r in rows[1:]]

    return {
        "format": 1,
        "max_file": info["max_file"],
        "fps": info["fps"],
        "units": info["units"],
        "frames": frame_floats,
        "match_frame": m_frame,
        "nodes": nodes,
        "cameras": cams,
    }


def close_octane_ipr(client: Any, settle_s: float = 0.5) -> bool:
    """Close Max's Octane IPR viewport and pump Max's message loop so VRAM is released."""
    code = r"""
try:
    was_open = int(rt.OctaneMaxFPI.ViewportGetWindowState()) == 1
    if was_open:
        rt.OctaneMaxFPI.ViewportSetWindowState(0)
    result = was_open
except Exception:
    result = False
"""
    was_open = bool(_run_max_python(client, code, timeout=15.0))
    if was_open and settle_s > 0:
        client.pause(settle_s)
    return was_open


def export_ocs(
    client: Any,
    path: Optional[str] = None,
    frames: Any = None,
    include_defaults: bool = False,
    camera: Optional[str] = None,
    overwrite: bool = False,
    pause_render: bool = True,
    close_ipr: bool = True,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Export Octane's live scene graph inside 3ds Max to .ocs via PowerOCS (octane.dll).

    Requires the Octane viewport in 3ds Max to hold scene geometry. By default pauses
    Max's Octane render before dumping and closes Max's Octane IPR afterwards (pumping
    Max's message loop) so VRAM is freed before Studio loads the .ocs.
    When `frames` spans 2+ frames, samples Max and bakes animation into a copy.
    """
    info = get_scene_info(client)
    _, _, out_path, warnings = resolve_export_target(info, ".ocs", path=path, overwrite=overwrite)

    code = f"""
import ctypes, os, time

path = {out_path!r}
include_defaults = {bool(include_defaults)!r}
pause_render = {bool(pause_render)!r}

_EXPORTS = {{
    "isValid": (b"?isValid@ApiProjectManager@Octane@@SA_NXZ", ctypes.c_bool),
    "rootNodeGraph": (b"?rootNodeGraph@ApiProjectManager@Octane@@SAAEAVApiRootNodeGraph@2@XZ", ctypes.c_void_p),
    "exportToFile": (b"?exportToFile@ApiRootNodeGraph@Octane@@QEBA_NPEBD_N@Z",
                     ctypes.c_bool, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_bool),
}}

k32 = ctypes.windll.kernel32
k32.GetModuleHandleW.restype = ctypes.c_void_p
k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
k32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]

handle = k32.GetModuleHandleW("octane.dll")
if not handle:
    raise RuntimeError("octane.dll is not loaded in this 3ds Max. Make Octane the renderer first.")
buf = ctypes.create_unicode_buffer(1024)
k32.GetModuleFileNameW(handle, buf, 1024)
dll = buf.value

fns, missing = {{}}, []
for name, (symbol, *types) in _EXPORTS.items():
    addr = k32.GetProcAddress(handle, symbol)
    if addr:
        fns[name] = ctypes.WINFUNCTYPE(*types)(addr)
    else:
        missing.append(name)
if missing:
    raise RuntimeError(
        f"{{dll}} does not export {{', '.join(missing)}}. "
        "The Octane version changed and the PowerOCS exporter cannot run; use method='orbx' instead."
    )
if not fns["isValid"]():
    raise RuntimeError("Octane has no live project loaded in 3ds Max.")

paused_max = False
if pause_render:
    p_addr = k32.GetProcAddress(handle, b"?pauseRendering@ApiRenderEngine@Octane@@SAXXZ")
    if p_addr:
        try:
            ctypes.WINFUNCTYPE(None)(p_addr)()
            paused_max = True
        except Exception:
            pass

os.makedirs(os.path.dirname(path), exist_ok=True)
if os.path.exists(path):
    os.remove(path)
t0 = time.time()
returned = fns["exportToFile"](fns["rootNodeGraph"](), path.encode("utf-8"), bool(include_defaults))
elapsed = round(time.time() - t0, 2)
if not os.path.exists(path):
    raise RuntimeError(f"Octane wrote no file (exportToFile returned {{returned}}).")

ver = None
try:
    ver = str(rt.dotNetClass("System.Diagnostics.FileVersionInfo").GetVersionInfo(dll).ProductVersion)
except Exception:
    pass

result = {{
    "path": path,
    "seconds": elapsed,
    "octane_dll": dll,
    "octane_version": ver,
    "returned": bool(returned),
    "paused_max": paused_max,
}}
"""
    raw = dict(_run_max_python(client, code, timeout=timeout))
    ipr_closed = False
    if close_ipr:
        try:
            ipr_closed = close_octane_ipr(client, settle_s=0.5)
        except Exception:
            pass
    audit = ocs_mod.audit(out_path)
    if audit["geometry"]["group_connected"] == 0:
        raise MaxOctaneError(
            "Octane held no geometry when exporting .ocs; the Octane viewport in 3ds Max must be rendering "
            "for method='ocs' (or use method='orbx', which needs no viewport)."
        )

    manifest = {
        "method": "ocs",
        "ocs": out_path,
        "max_file": info["max_file"],
        "frame": float(info["frame"]),
        "fps": float(info["fps"]),
        "units": info["units"],
        "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "seconds": raw["seconds"],
        "include_defaults": bool(include_defaults),
        "octane_dll": raw["octane_dll"],
        "octane_version": raw["octane_version"],
        "ok": audit["ok"],
        "problems": audit["problems"],
    }
    runner.write_json(out_path + ".json", manifest)

    final_path = out_path
    start_frame = float(info["frame"])
    end_frame = float(info["frame"])
    baked = False
    bake_report: Optional[dict[str, Any]] = None

    if frames is not None:
        frame_list = runner.expand_frames(frames)
        start_frame = float(frame_list[0])
        end_frame = float(frame_list[-1])
        if len(frame_list) >= 2:
            root_part, ext_part = os.path.splitext(out_path)
            baked_path = root_part + "_anim" + ext_part
            samples = sample_frames(client, frame_list, match_frame=float(info["frame"]), timeout=timeout)
            bake_report = bake_mod.bake(out_path, samples, baked_path, camera=camera)
            warnings.extend(bake_report.get("warnings") or [])
            final_path = baked_path
            baked = True

    warnings.extend(audit.get("warnings") or [])
    return {
        "method": "ocs",
        "path": final_path,
        "base_ocs": out_path,
        "baked": baked,
        "bytes": os.path.getsize(final_path),
        "seconds": raw["seconds"],
        "paused_max": bool(raw.get("paused_max", False)),
        "ipr_closed": ipr_closed,
        "audit": audit,
        "bake_report": bake_report,
        "fps": float(info["fps"]),
        "start_frame": start_frame,
        "frames": [int(round(start_frame)), int(round(end_frame))],
        "scene_info": info,
        "warnings": warnings,
    }
