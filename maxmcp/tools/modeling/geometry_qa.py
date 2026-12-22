"""Read-only evaluated geometry QA with explicit snapshot-only component IDs."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

from ._geometry_qa import analyze_triangles
from ._mesh import integer, target_script
from ...core.maxscript import safe_string
from ...core.sdk_values import plain_report
from ...server import client, mcp


def _snapshot_script(name: str, handle: int, path: str, max_faces: int) -> str:
    """No temporary node, selection change, modifier collapse, or undo entry."""
    return f'''(
        local qaMesh = undefined
        local qaFile = undefined
        try (
            {target_script(name, handle)}
            qaMesh = snapshotAsMesh obj
            if qaMesh == undefined do throw "Object does not provide an evaluated triangle mesh"
            local nv = getNumVerts qaMesh
            local nf = getNumFaces qaMesh
            if nf > {max_faces} or nv > {max_faces * 3} do throw "Geometry QA limit exceeded; reduce subdivision or raise max_faces (at most 500000)"
            qaFile = createFile "{safe_string(path)}" encoding:#utf8 writeBOM:false
            if qaFile == undefined do throw "Cannot create geometry QA snapshot file"
            format "NAME|%\\n" ((dotNetClass "System.Convert").ToBase64String ((dotNetClass "System.Text.Encoding").UTF8.GetBytes obj.name)) to:qaFile
            format "META|%|%|%|%|%\\n" (formattedPrint ((getHandleByAnim obj) as integer64) format:"d") nv nf obj.modifiers.count (currentTime as integer) to:qaFile
            in coordsys world (
                for i = 1 to nv do (
                    local p = getVert qaMesh i
                    format "V|%,%,%\\n" (formattedPrint p.x format:".9g") (formattedPrint p.y format:".9g") (formattedPrint p.z format:".9g") to:qaFile
                )
            )
            for i = 1 to nf do (
                local f = getFace qaMesh i
                format "F|%,%,%\\n" (f.x as integer) (f.y as integer) (f.z as integer) to:qaFile
            )
            close qaFile
            qaFile = undefined
            delete qaMesh
            qaMesh = undefined
            "OK"
        ) catch (
            local detail = getCurrentException() as string
            if qaFile != undefined do try (close qaFile) catch ()
            if qaMesh != undefined do try (delete qaMesh) catch ()
            "__ERROR__|" + detail
        )
    )'''


def _parse_snapshot(raw: bytes) -> tuple[dict[str, Any], list[list[float]], list[list[int]]]:
    try:
        lines = raw.decode("ascii").splitlines()
        if len(lines) < 2 or not lines[0].startswith("NAME|") or not lines[1].startswith("META|"):
            raise ValueError("missing metadata")
        meta = lines[1].split("|")
        if len(meta) != 6:
            raise ValueError("invalid metadata")
        handle, nv, nf, modifiers, ticks = map(int, meta[1:])
        if handle <= 0 or min(nv, nf, modifiers) < 0 or len(lines) != 2 + nv + nf:
            raise ValueError("incomplete counts")
        vertices = []
        for line in lines[2:2 + nv]:
            if not line.startswith("V|"):
                raise ValueError("missing vertex")
            vertices.append([float(v) for v in line[2:].split(",")])
        faces = []
        for line in lines[2 + nv:]:
            if not line.startswith("F|"):
                raise ValueError("missing triangle")
            faces.append([int(v) for v in line[2:].split(",")])
        identity = {
            "name": base64.b64decode(lines[0][5:], validate=True).decode("utf-8"),
            "handle": handle, "modifiers_above": modifiers, "time_ticks": ticks,
            "snapshot_token": hashlib.sha256(raw).hexdigest()[:24],
        }
        return identity, vertices, faces
    except (ValueError, UnicodeError) as exc:
        raise RuntimeError(f"Incomplete or invalid geometry snapshot: {exc}") from exc


def _with_sdk(name: str, handle: int, limit: int, area_epsilon: float) -> dict[str, Any] | None:
    """Identity and report by node.mesh_qa(), inside 3ds Max, where a mesh of any size is measured in place; None where
    the snapshot has to answer (no such node, no mesh)."""
    sdk = sys.modules.get("_mx")
    if sdk is None:
        return None
    try:
        if handle or name:
            node = sdk.nodes[handle or name]
        else:
            [node] = sdk.selection
        if name and node.name != name:
            return None
        found = plain_report(node.mesh_qa(limit=limit, area_epsilon=area_epsilon))
        identity = {"name": node.name, "handle": node.handle, "modifiers_above": len(node.modifiers),
                    "time_ticks": round(sdk.frame() * 4800 / sdk.timeline()[2])}
    except (sdk.MaxError, ValueError):
        return None
    bounds, pieces = found["bounds"], found["components"]
    report = {
        "counts": {"vertices": found["vertices"], "triangles": found["triangles"], "unique_edges": found["edges"],
                   "edge_connected_components": pieces["count"]},
        "bounds": bounds and {"min": bounds[0], "max": bounds[1]},
        "empty": not found["triangles"],
        "area": found["area"],
        "area_epsilon": found["area_epsilon"],
        "area_epsilon_mode": "explicit" if area_epsilon > 0 else "bbox_diagonal_squared_times_1e-12",
        "issues": {kind: {**issue, "truncated": issue["count"] > len(issue["samples"])}
                   for kind, issue in found["issues"].items()},
        "components": {
            "count": pieces["count"],
            "samples": [{"first_face": piece["first_face"], "sample_center": piece["center"], "faces": piece["faces"],
                         "area": piece["area"], "has_boundary": piece["open"],
                         "has_non_manifold_edge": piece["non_manifold"],
                         "has_winding_conflict": piece["winding_conflict"],
                         "has_degenerate_face": piece["degenerate"]} for piece in pieces["samples"]],
            "truncated": pieces["count"] > len(pieces["samples"]),
            "connectivity": "shared vertex-index edge; isolated vertices excluded",
        },
    }
    token = hashlib.sha256(json.dumps([identity, report]).encode()).hexdigest()[:24]
    return {**identity, "snapshot_token": token, **report}


def _with_snapshot(name: str, handle: int, limit: int, max_faces: int, area_epsilon: float) -> dict[str, Any]:
    """Identity and report from a file of the mesh's vertices and triangles."""
    # A bounded scratch file avoids returning megabytes of triangles through
    # the bridge and exposing them in the MCP response. Max always frees its
    # transient TriMesh, including error paths; Python owns the scratch path.
    with tempfile.TemporaryDirectory(prefix="mcp_geometry_qa_") as directory:
        path = Path(directory) / "snapshot.txt"
        # The native bridge writes the same snapshot without formatting every
        # vertex in MAXScript.
        if client.native_available:
            request = {"name": name, "handle": handle, "path": str(path), "max_faces": max_faces}
            response = str(client.send_command(
                json.dumps(request), cmd_type="native:geometry_snapshot"
            ).get("result", ""))
        else:
            response = str(client.send_command(
                _snapshot_script(name, handle, path.as_posix(), max_faces)
            ).get("result", ""))
        if response.startswith("__ERROR__|"):
            raise RuntimeError(response.split("|", 1)[1])
        if response != "OK":
            raise RuntimeError("Geometry QA returned no complete snapshot")
        raw = path.read_bytes()
    identity, vertices, faces = _parse_snapshot(raw)
    if len(faces) > max_faces or len(vertices) > 3 * max_faces:
        raise RuntimeError("Geometry QA snapshot exceeded the requested limit")
    return {**identity, **analyze_triangles(vertices, faces, limit=limit, area_epsilon=area_epsilon)}


@mcp.tool()
def geometry_qa(
    name: str = "",
    handle: int = 0,
    limit: int = 12,
    max_faces: int = 500000,
    area_epsilon: float = 0.0,
) -> dict[str, Any]:
    """Check evaluated mesh topology without changing the scene or collapsing its stack.

    Pass name/handle, or omit both for the one selected node. Counts boundary
    edges, >2-face non-manifold edges, inconsistent adjacent triangle winding,
    degenerate/duplicate triangles, disconnected edge-components and isolated
    vertices. Samples include world positions; limit=1..100 caps samples only.
    All geometry is checked: inside 3ds Max (mx.qa) at any size, elsewhere up to
    max_faces (at most 500000; vertices capped at 3*max_faces). A limit failure
    never returns partial QA; limits is null where none applied.
    area_epsilon uses squared scene units; 0 chooses bbox_diagonal^2 * 1e-12.
    IDs are evaluated snapshot vertices/triangles, NOT inspect_mesh base-cage IDs.
    Use sample centers to inspect the base cage before editing. snapshot_token
    identifies this report only and is not a mesh_edit expected_mesh token.
    Open boundaries/separate components can be intentional. No welding, repair,
    self-intersection, thickness, vertex-manifoldness, or custom-normal checks.
    """
    integer(limit, "limit", high=100)
    if handle:
        integer(handle, "handle", high=2**63-1)
    if (isinstance(area_epsilon, bool) or not isinstance(area_epsilon, (int, float))
            or not math.isfinite(area_epsilon) or area_epsilon < 0):
        raise ValueError("area_epsilon must be a nonnegative finite number")
    report = _with_sdk(name, handle, limit, area_epsilon)
    most: int | None = None
    if report is None:
        most = integer(max_faces, "max_faces", high=500000)
        report = _with_snapshot(name, handle, limit, most, area_epsilon)
    return {
        **report,
        "scope": "evaluated_triangle_mesh", "space": "world",
        "complete": True,
        "limits": {"max_faces": most, "max_vertices": most and 3 * most, "samples_per_issue": limit},
        "notes": [
            "Triangle/vertex samples belong to this evaluated snapshot, not the Editable Poly base cage. Re-inspect the base near sample centers before editing.",
            "Topology uses vertex indices without welding. Open boundaries and disconnected components may be intentional.",
            "Adjacent winding checks exclude degenerate faces and non-manifold edges; consistent winding does not establish outward or custom normals.",
            "Not checked: self/inter-object intersections, thickness, vertex-manifoldness, UVs or custom normals. Limits apply after Max evaluates the snapshot.",
        ],
    }
