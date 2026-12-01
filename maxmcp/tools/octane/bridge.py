"""Octane Standalone bridge tools: status, raw Lua, send, render, jobs, compare and sync.

They run identically in the MCP server process and inside 3ds Max's Python.
"""

from __future__ import annotations

from typing import Any, List, Optional, Sequence, Union

from ...server import client, mcp
from . import _compare as compare_mod
from . import _headless as headless_mod
from . import _link as link_mod
from . import _lua_jobs as lua_jobs
from . import _maxside as maxside
from . import _ocs as ocs_mod
from . import _runner as runner
from . import _studio as studio_mod
from . import _sync as sync_mod

_VALID_TARGETS = ("studio", "headless")
_VALID_METHODS = ("orbx", "ocs")
_VALID_INTO = ("new", "append")
_VALID_PARTS = frozenset({"geometry", "materials", "lights", "camera", "render_settings"})


def _validate_target(target: str) -> str:
    t = str(target or "studio").strip().lower()
    if t not in _VALID_TARGETS:
        raise ValueError(f"target must be 'studio' or 'headless', got {target!r}")
    return t


def _parse_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@mcp.tool()
def octane_status(
    target: str = "studio",
    url: Optional[str] = None,
    queue: Optional[str] = None,
    start: bool = False,
    stop: bool = False,
) -> dict[str, Any]:
    """Inspect Octane Standalone status: Studio MCP endpoint or headless job server.

    target: "studio" (Otoy's MCP endpoint, default http://localhost:8180/mcp) or
      "headless" (the managed octane-cli job server).
    url: override Studio MCP URL (only for target="studio").
    queue: override headless queue folder (only for target="headless").
    start: when True on target="headless", start the headless server if it is not running.
    stop: when True on target="headless", end the headless server (a running job is cancelled),
      which frees its GPU memory and licence at once; left alone it exits after 30 idle minutes.
    """
    t = _validate_target(target)
    if start and stop:
        raise ValueError("start and stop cannot both be True")
    if stop and t != "headless":
        raise ValueError("stop is for target='headless': Studio is the user's own application")
    if t == "studio":
        endpoint = url or studio_mod.DEFAULT_URL
        st = studio_mod.Studio(endpoint)
        try:
            fields = st.status()
        except studio_mod.StudioError as exc:
            return {
                "target": "studio",
                "reachable": False,
                "url": endpoint,
                "reason": str(exc),
            }
        res_raw = fields.get("resolution") or ""
        resolution = None
        if isinstance(res_raw, str) and "x" in res_raw:
            parts = res_raw.split("x", 1)
            w, h = _parse_int(parts[0]), _parse_int(parts[1])
            if w is not None and h is not None:
                resolution = [w, h]
        return {
            "target": "studio",
            "reachable": True,
            "url": endpoint,
            "version": fields.get("version") or "",
            "project": fields.get("project") or "",
            "loaded_from_package": fields.get("loaded_from_package") == "true",
            "items": _parse_int(fields.get("items"), 0),
            "time_start": _parse_float(fields.get("time_start"), 0.0),
            "time_end": _parse_float(fields.get("time_end"), 0.0),
            "render_target": fields.get("render_target") or "",
            "resolution": resolution,
            "devices": _parse_int(fields.get("devices"), 0),
        }

    h = headless_mod.Headless(queue or headless_mod.QUEUE)
    stopped: Optional[dict[str, Any]] = None
    if stop:
        stopped = h.stop(pump=client.pause)
    if start and not h.running():
        st_info = h.ensure_ready(pump=client.pause)
    else:
        st_info = h.status()
    out: dict[str, Any] = {
        "target": "headless",
        "reachable": bool(st_info.get("ready")),
        **st_info,
        "available_executables": headless_mod.find_executables(),
    }
    if stopped is not None:
        out["stopped"] = stopped
    return out


@mcp.tool()
def octane_lua(
    script: str,
    args: Optional[List[str]] = None,
    target: str = "studio",
    timeout: int = 60,
    max_bytes: int = 65536,
    url: Optional[str] = None,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Run a raw Octane Lua script on Studio (via Otoy's MCP) or headless Octane.

    script: Lua 5.3 source executed inside Octane.
    args: optional list of string arguments (available as arg[1]..arg[n]).
    target: "studio" (default) or "headless" (started on demand if not running).
    timeout: max seconds to wait (1..600 for Studio).
    max_bytes: output size cap in bytes (Studio).
    """
    t = _validate_target(target)
    arg_list = [str(a) for a in (args or ())]
    if t == "studio":
        endpoint = url or studio_mod.DEFAULT_URL
        st = studio_mod.Studio(endpoint)
        try:
            raw = st.lua_raw(script, args=arg_list, timeout=timeout, max_bytes=max_bytes)
        except studio_mod.StudioError as exc:
            return {"status": "error", "code": "BRIDGE_DOWN", "error": str(exc)}
        return {
            "target": "studio",
            "url": endpoint,
            "output": raw.get("output", ""),
            "exit_code": int(raw.get("exitCode", 0) or 0),
            "truncated": bool(raw.get("truncated", False)),
        }

    h = headless_mod.Headless(queue or headless_mod.QUEUE)
    try:
        h.ensure_ready(pump=client.pause)
        res = h.run(script, args=arg_list, timeout=timeout, kind="lua", pump=client.pause)
    except headless_mod.HeadlessError as exc:
        return {"status": "error", "error": str(exc)}
    return {
        "target": "headless",
        "queue": h.queue,
        "job_id": res.get("id", ""),
        "output": res.get("output", ""),
        "exit_code": int(res.get("exitCode", 0) or 0),
        "seconds": float(res.get("seconds", 0.0) or 0.0),
        "truncated": bool(res.get("truncated", False)),
    }


def _norm_path(p: str) -> str:
    return p.replace("\\", "/").lower()


def _run_target_lua(
    target: str,
    script: str,
    args: List[str],
    *,
    timeout: int = 600,
    url: Optional[str] = None,
    queue: Optional[str] = None,
    kind: str = "lua",
) -> str:
    """Execute a bridge Lua snippet on either Studio or headless Octane and return its stdout."""
    if target == "studio":
        st = studio_mod.Studio(url or studio_mod.DEFAULT_URL)
        return st.lua(script, args=args, timeout=timeout, max_bytes=262144)
    h = headless_mod.Headless(queue or headless_mod.QUEUE)
    h.ensure_ready(pump=client.pause)
    res = h.run(script, args=args, timeout=timeout, kind=kind, pump=client.pause)
    return str(res.get("output", ""))


def _parse_json_field(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw:
        return default
    try:
        return __import__("json").loads(raw)
    except ValueError:
        return default


@mcp.tool()
def octane_send(
    method: str = "orbx",
    target: str = "studio",
    into: str = "new",
    discard: bool = False,
    parts: Optional[List[str]] = None,
    frames: Any = None,
    path: Optional[str] = None,
    nodes: Any = None,
    layers: Any = None,
    name: Optional[str] = None,
    reference: Optional[bool] = None,
    include_children: bool = True,
    include_lights: Optional[bool] = None,
    close_ipr: bool = True,
    link: Optional[Union[dict, str]] = None,
    overwrite: bool = False,
    url: Optional[str] = None,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Export the 3ds Max scene (or selected geometry/layers) and load or append it in Octane Standalone.

    method: "orbx" (default, supported Octane plugin export; needs no Octane viewport) or
      "ocs" (PowerOCS research export via octane.dll; requires the Octane viewport in Max to be rendering).
    target: "studio" (Otoy's MCP endpoint, default) or "headless" (managed octane-cli job server).
    into: "new" (default; loads into a fresh Octane scene) or "append" (imports beside what is
      already open in Octane without replacing it; skips duplicate render targets unless asked).
    discard: required (True) when into="new" would replace an unrelated non-empty project open
      in Studio, or start over a reference workspace that Octane saved (its lookdev). The open
      project never needs it on headless (our own process) or when re-sending into the same `link`.
    parts: append only (when reference=False) — optional subset of
      ["geometry", "materials", "lights", "camera", "render_settings"].
    frames: optional frame or range, e.g. 10, (0, 100) or {"start": 0, "end": 100, "step": 5}.
      Bakes animation for OCS; sets ORBX range.
    path: optional export folder or file path. Without it the export goes beside the scene file
      (the temp folder for an unsaved scene).
    nodes: ORBX selective export — "selected", a node name/glob, or a list of names/globs/handles.
    layers: ORBX selective export — Max layer name/glob or list of layer names/globs.
    name: optional label for the exported file, its folder and the GT_REFERENCE node (e.g. "car", "speaker").
    reference: when True (default for ORBX -> Studio when parts is None; a re-send with `link=`
      keeps what the link was sent as), loads the export as a
      GT_REFERENCE node inside a clean .ocs workspace wired into a "Max Sources" Geometry Group so
      Studio is never trapped inside an .orbx package and multiple ORBX exports combine cleanly.
      Re-sending with `link=` updates that reference node in place without touching Studio lookdev:
      a saved workspace that is not open is opened, and a reference node that was renamed or
      deleted in Octane comes back as a new node beside what is there.
    include_children: when True (default), `nodes` includes descendants in the hierarchy.
    include_lights: include Max lights in selective ORBX export (defaults to False when filtering, True otherwise).
    close_ipr: OCS only — close Max's Octane IPR after the dump (default) so Max frees the GPU
      before Octane loads the scene.
    link: optional previous link dict or path; recognizes re-sends without needing discard=True.
    overwrite: when True, attempts to replace the target filename if unlocked; locked files still
      auto-version so Max never pops an overwrite dialog.
    url: Studio's MCP endpoint when it is not the default (or the link's).
    queue: the headless job server's queue folder when it is not the default (or the link's).
    """
    import json as _json
    import os

    m = str(method or "orbx").strip().lower()
    if m not in _VALID_METHODS:
        raise ValueError(f"method must be 'orbx' or 'ocs', got {method!r}")
    t = _validate_target(target)
    mode = str(into or "new").strip().lower()
    if mode not in _VALID_INTO:
        raise ValueError(f"into must be 'new' or 'append', got {into!r}")

    clean_parts: Optional[list[str]] = None
    if parts is not None:
        if mode != "append":
            raise ValueError("parts is only supported with into='append'")
        clean_parts = [str(p).strip().lower() for p in parts]
        bad = [p for p in clean_parts if p not in _VALID_PARTS]
        if bad:
            raise ValueError(f"unknown parts {bad!r}; valid parts: {sorted(_VALID_PARTS)}")

    existing_link: Optional[dict[str, Any]] = None
    allowed_projects: list[str] = []
    if link is not None:
        existing_link = link_mod.load_link(link)
        for p in (
            existing_link.get("octane_project"),
            existing_link.get("workspace_ocs"),
            existing_link.get("export_path"),
        ):
            if isinstance(p, str) and p:
                allowed_projects.append(p)
        for h_item in existing_link.get("history") or ():
            ep = h_item.get("export_path") if isinstance(h_item, dict) else None
            if isinstance(ep, str) and ep:
                allowed_projects.append(ep)
        # Inherit selective filter & label from previous link when re-sending unless overridden
        if nodes is None and existing_link.get("nodes") is not None:
            nodes = existing_link.get("nodes")
        if layers is None and existing_link.get("layers") is not None:
            layers = existing_link.get("layers")
        if name is None and existing_link.get("ref_node"):
            name = str(existing_link["ref_node"])

    # Default reference mode: what the link was sent as on a re-send, else True for ORBX -> Studio
    # (unless parts filtering was explicitly requested)
    if reference is None:
        if existing_link is not None and existing_link.get("reference") is not None and clean_parts is None:
            use_reference = bool(existing_link["reference"])
        else:
            use_reference = (m == "orbx" and t == "studio" and clean_parts is None)
    else:
        use_reference = bool(reference)
        if use_reference and clean_parts is not None:
            raise ValueError("parts filtering cannot be combined with reference=True; pass reference=False")

    if m == "ocs" and (nodes is not None or layers is not None):
        raise ValueError("Selective nodes/layers export is supported with method='orbx' only")

    endpoint = (url or (existing_link or {}).get("url") or studio_mod.DEFAULT_URL) if t == "studio" else None
    h_queue = (queue or (existing_link or {}).get("queue") or headless_mod.QUEUE) if t == "headless" else None
    effective_discard = True if t == "headless" else bool(discard)

    # Preflight Studio state BEFORE spending time exporting if into="new" would refuse.
    # Note: updating an existing reference link in-place never discards the Studio project.
    is_ref_update = use_reference and existing_link is not None and bool(existing_link.get("ref_node"))
    if t == "studio":
        st = studio_mod.Studio(endpoint or studio_mod.DEFAULT_URL)
        try:
            st_fields = st.status()
        except studio_mod.StudioError as exc:
            return {"status": "error", "code": "BRIDGE_DOWN", "error": str(exc)}
        cur_items = _parse_int(st_fields.get("items"), 0) or 0
        cur_proj = str(st_fields.get("project") or "")
        allowed_norm = {_norm_path(p) for p in allowed_projects}
        if (
            mode == "new"
            and not is_ref_update
            and cur_items > 0
            and not effective_discard
            and _norm_path(cur_proj) not in allowed_norm
        ):
            label = cur_proj or "(unsaved project)"
            return {
                "status": "error",
                "code": "SCENE_CONFLICT",
                "error": (
                    f"Studio has {label} open with {cur_items} items; ask before discarding it "
                    "(pass discard=True to replace, or into='append' to keep it)."
                ),
                "details": {"project": cur_proj, "items": cur_items},
            }

    # Export from 3ds Max.
    # For OCS: pause Max's Octane render before dumping and close Max's IPR afterwards
    # (close_ipr=True) so Max frees GPU/VRAM before Studio loads the .ocs.
    # Note: never call octane.render.pause() on Studio+ 2027.1 Beta 1 via Lua — it crashes
    # Studio as soon as the user clicks a Render Target afterwards.
    try:
        if m == "orbx":
            exp = maxside.export_orbx(
                client,
                path=path,
                frames=frames,
                overwrite=overwrite,
                nodes=nodes,
                layers=layers,
                name=name,
                include_children=include_children,
                include_lights=include_lights,
            )
        else:
            exp = maxside.export_ocs(
                client,
                path=path,
                frames=frames,
                overwrite=overwrite,
                pause_render=True,
                close_ipr=bool(close_ipr),
            )
    except maxside.MaxOctaneError as exc:
        return {"status": "error", "error": str(exc)}

    export_path = str(exp["path"])
    warnings: list[str] = list(exp.get("warnings") or [])

    # Safety: never pass an .ocs with missing asset files to importFromFile (pops dialogs even under --no-gui).
    if export_path.lower().endswith(".ocs"):
        missing_assets = ocs_mod.scan_missing_files(export_path)
        if missing_assets and (mode == "append" or use_reference):
            return {
                "status": "error",
                "error": (
                    f"Refused to import {export_path}: {len(missing_assets)} referenced asset file(s) are missing "
                    "(Octane would pop a file dialog per missing file)."
                ),
                "details": {"missing_files": missing_assets[:20]},
            }
        if missing_assets:
            warnings.append(f"{len(missing_assets)} referenced asset file(s) missing; loaded with callback")

    ref_node_name: Optional[str] = None
    workspace_ocs: Optional[str] = None
    try:
        if use_reference:
            ref_node_name = name or (existing_link or {}).get("ref_node") or link_mod._base_name(export_path)
            sidecar_dir = (
                os.path.dirname(os.path.abspath(str(existing_link["link_path"])))
                if (existing_link and existing_link.get("link_path"))
                else link_mod.link_dir_for(export_path, ref_node_name)
            )
            os.makedirs(sidecar_dir, exist_ok=True)
            workspace_ocs = os.path.join(sidecar_dir, "workspace.ocs")
            res_wh = exp.get("resolution") or [0, 0]
            ref_mode = "update" if is_ref_update else mode
            out_text = _run_target_lua(
                t,
                lua_jobs.SEND_REFERENCE,
                [
                    export_path.replace("\\", "/"),
                    ref_node_name,
                    ref_mode,
                    workspace_ocs.replace("\\", "/"),
                    "1" if effective_discard else "0",
                    _json.dumps(allowed_projects),
                    str(int(res_wh[0]) if len(res_wh) >= 2 else 0),
                    str(int(res_wh[1]) if len(res_wh) >= 2 else 0),
                    # The caller's own discard: effective_discard is always on for headless, and
                    # that must not start over a workspace file saved with lookdev.
                    "1" if discard else "0",
                ],
                timeout=600,
                url=endpoint,
                queue=h_queue,
                kind="load" if ref_mode == "new" else "append",
            )
        elif mode == "new":
            out_text = _run_target_lua(
                t,
                lua_jobs.SEND_NEW,
                [
                    export_path.replace("\\", "/"),
                    "1" if effective_discard else "0",
                    _json.dumps(allowed_projects),
                ],
                timeout=600,
                url=endpoint,
                queue=h_queue,
                kind="load",
            )
        else:
            out_text = _run_target_lua(
                t,
                lua_jobs.SEND_APPEND,
                [
                    export_path.replace("\\", "/"),
                    _json.dumps(clean_parts) if clean_parts is not None else "",
                ],
                timeout=600,
                url=endpoint,
                queue=h_queue,
                kind="append",
            )
    except (studio_mod.StudioError, headless_mod.HeadlessError) as exc:
        return {"status": "error", "error": str(exc), "details": {"export_path": export_path}}

    fields = lua_jobs.fields(out_text)
    if "refused" in fields:
        refusal: dict[str, Any] = {
            "status": "error",
            "code": "SCENE_CONFLICT",
            "error": str(fields["refused"]),
            "details": {"export_path": export_path},
        }
        if fields.get("refused_kind") == "workspace" and workspace_ocs:
            link_json = os.path.join(os.path.dirname(workspace_ocs), "link.json")
            link_shown = link_json.replace("\\", "/")
            refusal["hint"] = (
                (f'Pass link="{link_shown}" to update its reference in place' if os.path.isfile(link_json)
                 else "Send under another name")
                + ", or discard=True once the user agrees to lose that workspace."
            )
        return refusal
    if (mode == "new" or use_reference) and fields.get("loaded") != "true":
        return {
            "status": "error",
            "error": f"Octane could not load {export_path}",
            "details": {"export_path": export_path, "fields": fields},
        }

    imported = _parse_json_field(fields.get("imported_json"), [])
    if not isinstance(imported, list):
        imported = []
    missing_raw = fields.get("missing_file") or []
    missing_list = missing_raw if isinstance(missing_raw, list) else [missing_raw]
    if missing_list:
        warnings.append(f"Octane reported {len(missing_list)} missing file(s): {', '.join(missing_list[:5])}")

    octane_project = str(fields.get("project") or (workspace_ocs or export_path if mode == "new" else ""))
    scene_info = exp.get("scene_info") or {}

    record = link_mod.save_link(
        export_path=export_path,
        method=m,
        target=t,
        into=mode,
        max_file=str(scene_info.get("max_file") or ""),
        octane_project=octane_project,
        imported=imported,
        fps=float(exp.get("fps") or 30.0),
        start_frame=float(exp.get("start_frame") or 0.0),
        frames=list(exp.get("frames") or [0, 0]),
        url=endpoint,
        queue=h_queue,
        existing=existing_link,
        name=name,
        reference=use_reference,
        ref_node=ref_node_name,
        workspace_ocs=workspace_ocs,
        nodes=nodes,
        layers=layers,
    )

    result: dict[str, Any] = dict(record)
    result["export"] = {
        "path": export_path,
        "bytes": int(exp.get("bytes") or 0),
        "seconds": float(exp.get("seconds") or 0.0),
        "baked": bool(exp.get("baked", False)),
        "paused_max": exp.get("paused_max"),
        "ipr_closed": exp.get("ipr_closed"),
        "exported_node_count": exp.get("exported_node_count"),
        "exported_nodes": exp.get("exported_nodes"),
    }
    result["octane"] = {
        "target": t,
        "into": mode,
        "reference": use_reference,
        "ref_node": fields.get("ref_node") or ref_node_name,
        "action": fields.get("action") or mode,
        "wired": fields.get("wired") == "true" if "wired" in fields else None,
        "project": octane_project,
        "items": _parse_int(fields.get("items") if "items" in fields else fields.get("items_after"), len(imported)),
        "imported_count": len(imported),
        "skipped_render_target": fields.get("skipped_render_target") == "true",
        "render_target": fields.get("render_target") or "",
        "time_start": _parse_float(fields.get("time_start"), 0.0),
        "time_end": _parse_float(fields.get("time_end"), 0.0),
        "missing": _parse_int(fields.get("missing"), 0),
    }
    if warnings:
        result["warnings"] = warnings
    return result


# ---- Phase 3: render, job, cancel + GPU guard -------------------------------

def _check_gpu_guard(gpus: Optional[Sequence[int]] = None) -> list[str]:
    """Return reasons not to start an Octane render now (Max Octane viewport or busy GPU >= 40%)."""
    reasons: list[str] = []
    try:
        vp = maxside.get_octane_viewport_state(client)
        if vp and vp.get("window") == 1 and int(vp.get("render") or 0) > 0:
            reasons.append(f"the Octane viewport in 3ds Max is rendering (render state {vp['render']})")
    except Exception:
        pass
    reasons.extend(runner.busy_gpus(gpus=gpus, threshold=runner.BUSY_GPU_PERCENT))
    return reasons


@mcp.tool()
def octane_render(
    link: Union[dict, str],
    frames: Any = None,
    samples: int = 512,
    size: Optional[List[int]] = None,
    out_dir: Optional[str] = None,
    image_format: str = "png8",
    wait: float = 0.0,
    allow_concurrent: bool = False,
    target: Optional[str] = None,
    max_seconds: int = 300,
    prefix: Optional[str] = None,
    gpus: Optional[List[int]] = None,
) -> dict[str, Any]:
    """Render frames from an Octane link (with GPU + Max Octane viewport check).

    Checks that Max's Octane viewport is not rendering and GPU utilization is below 40%
    unless allow_concurrent=True. Sequences default to target="headless" so 3ds Max
    stays responsive; single frames default to the link's target.

    frames: one frame, [start, end] (a range), {"start": 0, "end": 100, "step": 5}, or a list of
      three or more exact frames, rendered as given on either target. Default: the link's range.
    """
    import os

    fmt = str(image_format or "png8").strip().lower()
    if fmt not in headless_mod.FORMATS:
        raise ValueError(f"image_format must be one of {headless_mod.FORMATS}, got {image_format!r}")
    if samples <= 0:
        raise ValueError(f"samples must be positive, got {samples!r}")

    link_data = link_mod.load_link(link)
    export_path = str(link_data.get("export_path") or "")
    if not export_path or not os.path.isfile(export_path):
        return {"status": "error", "code": "NOT_FOUND", "error": f"Export file not found: {export_path!r}"}

    if frames is None:
        raw_frames = link_data.get("frames")
        if isinstance(raw_frames, list) and len(raw_frames) == 2:
            frame_list = runner.expand_frames((raw_frames[0], raw_frames[1]))
        else:
            frame_list = [int(round(float(link_data.get("start_frame") or 0.0)))]
    else:
        frame_list = runner.expand_frames(frames)

    chosen_target = _validate_target(target) if target else (
        "headless" if len(frame_list) > 1 else _validate_target(str(link_data.get("target") or "studio"))
    )

    if not allow_concurrent:
        reasons = _check_gpu_guard(gpus=gpus)
        if reasons:
            return {
                "status": "error",
                "code": "RENDER_BUSY",
                "error": "Refused to start Octane render: " + "; ".join(reasons),
                "hint": "Stop or close the Octane viewport / wait for the GPU, or pass allow_concurrent=True.",
                "details": {"reasons": reasons},
            }

    use_size: Optional[tuple[int, int]] = None
    if size is not None:
        if len(size) != 2 or int(size[0]) <= 0 or int(size[1]) <= 0:
            raise ValueError(f"size must be [width, height] with positive ints, got {size!r}")
        use_size = (int(size[0]), int(size[1]))

    use_prefix = prefix or str(link_data.get("name") or os.path.splitext(os.path.basename(export_path))[0])
    use_out_dir = os.path.abspath(
        out_dir or os.path.join(os.path.dirname(export_path), "renders", use_prefix)
    )
    fps = float(link_data.get("fps") or 30.0)
    start_frame = float(link_data.get("start_frame") or 0.0)

    if chosen_target == "headless":
        h = headless_mod.Headless(link_data.get("queue") or headless_mod.QUEUE)
        try:
            h.ensure_ready(gpus=gpus, pump=client.pause)
            st = h.status()
            if st.get("job"):
                return {
                    "status": "error",
                    "code": "RENDER_BUSY",
                    "error": f"Headless Octane is busy with job {st['job']}; check octane_job or cancel it first.",
                }
            if _norm_path(str(st.get("project") or "")) != _norm_path(export_path):
                loaded = h.load(export_path, pump=client.pause)
                if not loaded.get("ok"):
                    return {"status": "error", "error": f"Headless Octane could not load {export_path}: {loaded.get('text')}"}

            # The job renders exactly frame_list: a list of frames is not always a range.
            first, last = min(frame_list), max(frame_list)
            ranged = frame_list == list(range(first, last + 1))
            job_id = h.render(
                use_out_dir,
                first,
                last,
                frames=frame_list,
                size=use_size,
                samples=int(samples),
                max_seconds=int(max_seconds),
                image_format=fmt,
                prefix=use_prefix,
                project=export_path,
                fps=fps,
                start_frame=start_frame,
            )
        except headless_mod.HeadlessError as exc:
            return {"status": "error", "error": str(exc)}

        # frames is the span, as before; frame_list spells out a job that is not that whole range.
        asked_frames: dict[str, Any] = {"frames": [first, last], "frame_count": len(frame_list)}
        if not ranged:
            asked_frames["frame_list"] = list(frame_list)
        if wait and float(wait) > 0:
            h.wait(job_id, float(wait), pump=client.pause)
            polled = h.poll(job_id)
            return {
                "status": "done" if polled["done"] else "running",
                "target": "headless",
                "job_id": job_id,
                "queue": h.queue,
                "out_dir": use_out_dir,
                **asked_frames,
                **polled,
            }
        return {
            "status": "queued",
            "target": "headless",
            "job_id": job_id,
            "queue": h.queue,
            "out_dir": use_out_dir,
            **asked_frames,
            "samples": int(samples),
            "image_format": fmt,
        }

    # target == "studio"
    endpoint = link_data.get("url") or studio_mod.DEFAULT_URL
    st_client = studio_mod.Studio(endpoint)
    rendered: list[dict[str, Any]] = []
    try:
        for frame_num, img_path, secs in st_client.render(
            use_out_dir,
            frame_list,
            fps=fps,
            start_frame=start_frame,
            size=use_size,
            samples=int(samples),
            max_seconds=int(max_seconds),
            prefix=use_prefix,
            image_format=fmt,
        ):
            rendered.append({"frame": int(frame_num), "path": img_path, "seconds": secs})
    except studio_mod.StudioError as exc:
        if rendered:
            return {
                "status": "partial",
                "target": "studio",
                "out_dir": use_out_dir,
                "rendered": rendered,
                "warnings": [str(exc)],
            }
        return {"status": "error", "error": str(exc)}

    return {
        "status": "done",
        "target": "studio",
        "out_dir": use_out_dir,
        "frames": rendered,
        "file": rendered[-1]["path"] if rendered else None,
    }


@mcp.tool()
def octane_job(
    job_id: str,
    wait: float = 0.0,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Check progress or collect the result of a headless Octane job."""
    h = headless_mod.Headless(queue or headless_mod.QUEUE)
    try:
        if wait and float(wait) > 0:
            h.wait(job_id, float(wait), pump=client.pause)
        polled = h.poll(job_id)
        state = h.job_state(job_id)
    except headless_mod.HeadlessError as exc:  # an id that is not one: nothing was looked up
        return {"status": "error", "code": "BAD_PARAM", "error": str(exc)}
    return {
        "job_id": job_id,
        "state": state,
        "queue": h.queue,
        **polled,
    }


@mcp.tool()
def octane_cancel(
    job_id: Optional[str] = None,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Cancel a queued or running headless Octane job (default: currently running job)."""
    h = headless_mod.Headless(queue or headless_mod.QUEUE)
    try:
        cancelled_id = h.cancel(job_id)
    except headless_mod.HeadlessError as exc:  # an id that is not one: nothing was touched
        return {"status": "error", "code": "BAD_PARAM", "error": str(exc)}
    return {
        "cancelled": bool(cancelled_id),
        "job_id": cancelled_id,
        "queue": h.queue,
    }


# ---- Phase 4: compare (Max vs Octane and export vs export) ------------------

@mcp.tool()
def octane_compare(
    link: Union[dict, str],
    other: Optional[str] = None,
) -> dict[str, Any]:
    """Compare live 3ds Max vs Octane Standalone, or compare two .ocs export files.

    When `other` is omitted: compares Max vs Octane across materials, lights, camera
    and render target settings.
    When `other` is a path to a second .ocs: runs a node-by-node export diff (reusing PowerOCS diff).
    """
    import json as _json
    import os

    # Export vs export mode when `other` is provided
    if other is not None:
        path_a = link if isinstance(link, str) and link.lower().endswith(".ocs") else str(
            link_mod.load_link(link).get("export_path") or ""
        )
        if not path_a or not os.path.isfile(path_a):
            return {"status": "error", "code": "NOT_FOUND", "error": f"First .ocs file not found: {path_a!r}"}
        if not os.path.isfile(other):
            return {"status": "error", "code": "NOT_FOUND", "error": f"Second .ocs file not found: {other!r}"}
        return compare_mod.compare_exports(path_a, other)

    link_data = link_mod.load_link(link)
    t = _validate_target(str(link_data.get("target") or "studio"))
    endpoint = link_data.get("url") or studio_mod.DEFAULT_URL
    h_queue = link_data.get("queue") or headless_mod.QUEUE

    try:
        max_snap = maxside.inspect_max_scene(client)
    except maxside.MaxOctaneError as exc:
        return {"status": "error", "error": f"Could not inspect 3ds Max scene: {exc}"}

    try:
        oct_raw = _run_target_lua(
            t,
            lua_jobs.INSPECT_SCENE,
            [],
            timeout=60,
            url=endpoint,
            queue=h_queue,
            kind="compare",
        )
        oct_snap = _json.loads(oct_raw.strip().splitlines()[-1])
    except (studio_mod.StudioError, headless_mod.HeadlessError, ValueError, IndexError) as exc:
        return {"status": "error", "error": f"Could not inspect Octane scene: {exc}"}

    out = compare_mod.compare_max_and_octane(max_snap, oct_snap)
    out["link_path"] = link_data.get("link_path")
    out["method"] = link_data.get("method")
    out["target"] = t
    return out


# ---- Phase 5: 3-way incremental sync (OCS links only) -----------------------

@mcp.tool()
def octane_sync(
    link: Union[dict, str],
    apply: bool = False,
    remove: bool = False,
    close_ipr: bool = True,
) -> dict[str, Any]:
    """Preview (apply=False) or apply (apply=True) Max changes into Octane (OCS links only).

    Compares three versions: base (last sent), Max now (fresh OCS export), and Octane now.
    Changes where Octane still holds the base value are applied; changes where Octane also
    differs from base are reported as conflicts and Octane's value is preserved. What did not
    arrive (a conflict, a skipped change, a removal without remove=True) is offered again by the
    next sync.

    A preview keeps its export in the temp folder and leaves Max's Octane IPR open, since the
    apply that follows exports again; both pause Max's Octane render for the dump (paused_max).
    close_ipr (apply only) closes the IPR afterwards so Max frees the GPU.
    """
    import json as _json
    import os
    import tempfile

    link_data = link_mod.load_link(link)
    if str(link_data.get("method") or "").lower() != "ocs":
        return {
            "status": "error",
            "code": "BAD_PARAM",
            "error": (
                "Sync is supported on OCS links only; ORBX links cannot be diffed incrementally. "
                "Re-send with mx.octane.send(method='orbx', link=link) instead."
            ),
        }

    base_ocs = str(link_data.get("base_ocs") or "")
    if not base_ocs or not os.path.isfile(base_ocs):
        return {
            "status": "error",
            "code": "NOT_FOUND",
            "error": f"Sync base .ocs not found at {base_ocs!r}; send the scene with method='ocs' first.",
        }

    t = _validate_target(str(link_data.get("target") or "studio"))
    endpoint = link_data.get("url") or studio_mod.DEFAULT_URL
    h_queue = link_data.get("queue") or headless_mod.QUEUE

    export_dir = os.path.dirname(os.path.abspath(str(link_data.get("export_path") or base_ocs)))
    with tempfile.TemporaryDirectory(prefix="maxmcp_oct_sync_") as tmp_dir:
        # 1. Fresh OCS export from Max. An apply keeps it beside the link and closes Max's IPR
        #    after the dump to free GPU/VRAM; a preview only looks, so its export goes with the
        #    temp folder and the IPR stays for the apply that has to export again.
        try:
            fresh = maxside.export_ocs(
                client,
                path=export_dir if apply else os.path.join(tmp_dir, "max_now"),
                overwrite=False,
                pause_render=True,
                close_ipr=bool(close_ipr) and bool(apply),
            )
        except maxside.MaxOctaneError as exc:
            return {"status": "error", "error": str(exc)}
        fresh_path = str(fresh["path"])

        # 2. Read live Octane scene XML via EXPORT_SG_XML to a temp file
        oct_xml_path = os.path.join(tmp_dir, "octane_now.ocs")
        try:
            _run_target_lua(
                t,
                lua_jobs.EXPORT_SG_XML,
                [oct_xml_path.replace("\\", "/")],
                timeout=120,
                url=endpoint,
                queue=h_queue,
                kind="export_xml",
            )
        except (studio_mod.StudioError, headless_mod.HeadlessError) as exc:
            return {"status": "error", "error": f"Could not read live Octane scene: {exc}"}

        base_scene = ocs_mod.Scene(base_ocs)
        max_scene = ocs_mod.Scene(fresh_path)
        oct_scene = ocs_mod.Scene(oct_xml_path)

        plan = sync_mod.plan_sync(base_scene, max_scene, oct_scene)
        planned_added = {(item["node"], item["type"]) for item in plan["added"]}

        if not apply:
            return {
                "status": "preview",
                "applied": [],
                "planned": [
                    {k: v for k, v in ch.items() if k != "spec"}
                    for ch in plan["changes"]
                ],
                "conflicts": plan["conflicts"],
                "added": plan["added"],
                "removed": plan["removed"],
                "skipped": plan["skipped"],
                "fresh_ocs": None,  # a preview's export is not kept
                "base_ocs": base_ocs,
                "paused_max": bool(fresh.get("paused_max")),
            }

        # Before calling importFromFile for any added nodes, scan fresh_path for missing assets!
        if plan["added"]:
            missing_assets = ocs_mod.scan_missing_files(fresh_path)
            if missing_assets:
                for add_item in plan["added"]:
                    plan["skipped"].append({
                        "node": add_item["node"],
                        "type": add_item["type"],
                        "pin": None,
                        "reason": f"not imported: {len(missing_assets)} referenced file(s) missing in fresh export",
                    })
                plan["added"] = []

        # 3. Apply non-atomically in Octane
        plan_path = os.path.join(tmp_dir, "sync_plan.json")
        runner.write_json(plan_path, {
            "fresh_ocs": fresh_path.replace("\\", "/"),
            "changes": plan["changes"],
            "added": plan["added"],
            "removed": plan["removed"],
            "remove": bool(remove),
        })
        try:
            apply_raw = _run_target_lua(
                t,
                lua_jobs.SYNC_APPLY,
                [plan_path.replace("\\", "/")],
                timeout=300,
                url=endpoint,
                queue=h_queue,
                kind="sync",
            )
            apply_res = _json.loads(apply_raw.strip().splitlines()[-1])
        except (studio_mod.StudioError, headless_mod.HeadlessError, ValueError, IndexError) as exc:
            return {"status": "error", "error": f"Failed applying sync in Octane: {exc}"}

    applied = apply_res.get("applied") or []
    added_done = apply_res.get("added") or []
    removed_done = apply_res.get("removed") or []
    all_skipped = list(plan["skipped"]) + list(apply_res.get("skipped") or [])
    conflicts = plan["conflicts"]

    # Advance base.ocs only for what arrived in Octane: a node with a conflict or a skipped or
    # failed change keeps its old base, a removal Octane still holds stays in it, and an add that
    # was not imported stays out, so the next sync plans each of them again.
    def node_of(item: dict[str, Any]) -> tuple[str, str]:
        return (str(item.get("node") or ""), str(item.get("type") or ""))

    planned_removed = {node_of(item) for item in plan["removed"]}
    unadded = planned_added - {node_of(item) for item in added_done}
    kept_removed = planned_removed - ({node_of(item) for item in removed_done} if remove else set())
    held_nodes = ({node_of(c) for c in conflicts} | {node_of(s) for s in all_skipped}) - planned_added - planned_removed
    sync_mod.update_base_ocs(base_ocs, fresh_path, held_nodes, kept_removed=kept_removed, unadded=unadded)

    overall_status = "partial" if (conflicts or all_skipped) else "ok"
    out: dict[str, Any] = {
        "status": overall_status,
        "applied": applied,
        "added": added_done,
        "removed": removed_done if remove else [],
        "removed_in_max": plan["removed"],
        "conflicts": conflicts,
        "skipped": all_skipped,
        "fresh_ocs": fresh_path,
        "base_ocs": base_ocs,
    }
    if conflicts:
        out["warnings"] = [f"{len(conflicts)} conflict(s) preserved Octane's value"]
    return out
