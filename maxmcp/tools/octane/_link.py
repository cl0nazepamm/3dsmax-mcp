"""Link sidecar persistence: tracks what was sent from 3ds Max to Octane Standalone.

Stored beside the export as `<export_dir>/<name>.octane/link.json`, plus a
frozen copy of the last-sent `.ocs` (`base.ocs`) for 3-way sync on OCS links.
"""

from __future__ import annotations

import datetime
import os
import re
import shutil
from typing import Any, Optional, Union

from . import _runner as runner

LINK_VERSION = 1


def _base_name(export_path: str) -> str:
    stem = os.path.splitext(os.path.basename(export_path))[0]
    # Strip trailing _anim or _0001 version suffix so repeated sends share one link folder.
    stem = re.sub(r"_anim$", "", stem)
    stem = re.sub(r"_\d{4}$", "", stem)
    return stem or "scene"


def link_dir_for(export_path: str, name: Optional[str] = None) -> str:
    base = name or _base_name(export_path)
    return os.path.join(os.path.dirname(os.path.abspath(export_path)), f"{base}.octane")


def load_link(link: Union[dict[str, Any], str]) -> dict[str, Any]:
    """Load a link dict from either a dict (returned by send) or a path to link.json / .octane dir."""
    if isinstance(link, dict):
        lp = link.get("link_path")
        if isinstance(lp, str) and os.path.isfile(lp):
            disk = runner.read_json(lp)
            if isinstance(disk, dict):
                return disk
        return dict(link)
    if isinstance(link, str):
        p = os.path.abspath(link)
        if os.path.isdir(p):
            p = os.path.join(p, "link.json")
        data = runner.read_json(p)
        if not isinstance(data, dict):
            raise FileNotFoundError(f"Octane link file not found or unreadable: {p}")
        return data
    raise TypeError(f"link must be a dict or path string, got {type(link).__name__}")


def save_link(
    *,
    export_path: str,
    method: str,
    target: str,
    into: str,
    max_file: str,
    octane_project: str,
    imported: list[dict[str, Any]],
    fps: float,
    start_frame: float,
    frames: list[int],
    url: Optional[str] = None,
    queue: Optional[str] = None,
    existing: Optional[dict[str, Any]] = None,
    name: Optional[str] = None,
    reference: bool = False,
    ref_node: Optional[str] = None,
    workspace_ocs: Optional[str] = None,
    nodes: Any = None,
    layers: Any = None,
) -> dict[str, Any]:
    """Write or update the link sidecar record beside the export and return it."""
    if existing and existing.get("link_path"):
        link_path = os.path.abspath(str(existing["link_path"]))
        sidecar_dir = os.path.dirname(link_path)
        link_name = str(existing.get("name") or _base_name(export_path))
    else:
        link_name = name or _base_name(export_path)
        sidecar_dir = link_dir_for(export_path, link_name)
        link_path = os.path.join(sidecar_dir, "link.json")

    os.makedirs(sidecar_dir, exist_ok=True)
    export_abs = os.path.abspath(export_path)
    now = datetime.datetime.now().isoformat(timespec="seconds")

    # For OCS links, keep an immutable copy of what was last sent as the 3-way sync base.
    base_ocs: Optional[str] = None
    if method == "ocs" and os.path.isfile(export_abs):
        base_ocs = os.path.join(sidecar_dir, "base.ocs")
        shutil.copy2(export_abs, base_ocs)

    history = list((existing or {}).get("history") or [])
    history.append({"export_path": export_abs, "method": method, "into": into, "sent_at": now})

    record: dict[str, Any] = {
        "version": LINK_VERSION,
        "name": link_name,
        "link_path": link_path,
        "method": method,
        "target": target,
        "url": url,
        "queue": queue,
        "into": into,
        "max_file": max_file,
        "export_path": export_abs,
        "base_ocs": base_ocs,
        "octane_project": octane_project,
        "reference": bool(reference),
        "ref_node": ref_node,
        "workspace_ocs": workspace_ocs,
        "nodes": nodes,
        "layers": layers,
        "imported": imported,
        "fps": float(fps),
        "start_frame": float(start_frame),
        "frames": [int(f) for f in frames],
        "sent_at": now,
        "history": history[-20:],
    }
    runner.write_json(link_path, record)
    return record
