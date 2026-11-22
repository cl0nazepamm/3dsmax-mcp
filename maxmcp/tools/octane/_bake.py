"""Write animation sampled in 3ds Max into an exported .ocs.

Adapted from PowerOCS (powerocs/bake.py, commit a712e81).
"""

from __future__ import annotations

import json
import os
from typing import Any, Optional, Sequence

from . import _ocs as ocs
from . import _xform as xform

TOLERANCE = 1e-4      # metres, and matrix units scaled by the matrix size


def _close(a: Sequence[float], b: Sequence[float], tol: float) -> bool:
    size = max(1.0, max(abs(v) for v in a))
    return all(abs(x - y) <= tol * size for x, y in zip(a, b))


def _grid_key(m: Sequence[float], cell: float) -> tuple[int, int, int]:
    return (round(m[3] / cell), round(m[7] / cell), round(m[11] / cell))


def match_instances(
    scene: ocs.Scene,
    nodes: list[dict[str, Any]],
    scale: float,
    tol: float = TOLERANCE,
) -> tuple[dict[tuple[int, int], int], list[tuple[str, int]]]:
    """Pair scatter instances with sampled Max nodes.

    Returns (pairs, unmatched) where pairs[(scatter_index, instance)] is an
    index into nodes and unmatched lists (scatter name, instance). A Max node
    is used once. Where several nodes fit, the one named like the scatter
    wins, then the first.
    """
    cell = 0.01
    converted = [xform.matrix(n["match"], scale) for n in nodes]
    grid: dict[tuple[int, int, int], list[int]] = {}
    for i, m in enumerate(converted):
        grid.setdefault(_grid_key(m, cell), []).append(i)

    def candidates(m: Sequence[float]) -> list[int]:
        kx, ky, kz = _grid_key(m, cell)
        found: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for i in grid.get((kx + dx, ky + dy, kz + dz), ()):
                        if _close(m, converted[i], tol):
                            found.append(i)
        return sorted(found)

    used: set[int] = set()
    pairs: dict[tuple[int, int], int] = {}
    unmatched: list[tuple[str, int]] = []
    for s, sc in enumerate(scene.scatters()):
        name = sc.get("name") or ""
        hint = name[4:] if name.startswith("Sct-") else name
        track = scene.track(sc, "transforms")
        if track is None:
            continue
        for e, element in enumerate(track.data):
            free = [i for i in candidates(element[0]) if i not in used]
            if not free:
                unmatched.append((name, e))
                continue
            named = [i for i in free if nodes[i]["name"] == hint]
            pick = named[0] if named else free[0]
            used.add(pick)
            pairs[(s, e)] = pick
    return pairs, unmatched


def match_camera(
    scene: ocs.Scene,
    cameras: list[dict[str, Any]],
    scale: float,
    tol: float = TOLERANCE,
) -> Optional[dict[str, Any]]:
    """The sampled camera that stands where the .ocs render camera stands."""
    cam = scene.camera()
    if cam is None:
        return None
    pos_node = scene.pin_node(cam, "pos")
    target_node = scene.pin_node(cam, "target")
    if pos_node is None or target_node is None:
        return None
    pos_tr = scene.track(pos_node, "value")
    tgt_tr = scene.track(target_node, "value")
    if pos_tr is None or tgt_tr is None:
        return None
    pos = pos_tr.data[0][0][:3]
    target = tgt_tr.data[0][0][:3]
    for c in cameras:
        if (
            _close(pos, xform.point(c["match"]["pos"], scale), tol)
            and _close(target, xform.point(c["match"]["target"], scale), 10 * tol)
        ):
            return c
    return None


def _moving_groups(nodes: list[dict[str, Any]], scale: float, tol: float) -> list[list[str]]:
    """Names of nodes that coincide at the export frame but move differently."""
    groups: dict[tuple[float, ...], list[dict[str, Any]]] = {}
    for n in nodes:
        key = tuple(round(v, 4) for v in xform.matrix(n["match"], scale))
        groups.setdefault(key, []).append(n)
    odd: list[list[str]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        first = members[0]["tm"]
        for other in members[1:]:
            a, b = first, other["tm"]
            same = (a is None and b is None) or (
                a is not None and b is not None
                and all(_close(x, y, tol) for x, y in zip(a, b))
            )
            if not same:
                odd.append([m["name"] for m in members])
                break
    return odd


def bake(
    ocs_path: str,
    samples: dict[str, Any],
    out_path: str,
    camera: Optional[str] = None,
    tol: float = TOLERANCE,
) -> dict[str, Any]:
    """Write samples into a copy of ocs_path. Returns a report dict."""
    scene = ocs.Scene(ocs_path)
    scale = xform.meters_per_unit(samples["units"]["type"], samples["units"]["scale"])
    frames = samples["frames"]
    fps = float(samples["fps"])
    times = [(f - frames[0]) / fps for f in frames]
    if len(times) < 2:
        raise ValueError("need at least two frames to bake")
    report: dict[str, Any] = {
        "source": scene.path,
        "out": os.path.abspath(out_path),
        "frames": [frames[0], frames[-1]],
        "samples": len(frames),
        "fps": fps,
        "warnings": [],
    }

    # camera
    cams = samples.get("cameras", [])
    if camera is not None:
        cam = next((c for c in cams if c["name"] == camera), None)
        if cam is None:
            raise ValueError(f"no sampled camera named {camera!r}")
    else:
        cam = match_camera(scene, cams, scale, tol)
    report["camera"] = cam["name"] if cam else None
    if cam is None:
        report["warnings"].append(
            "no sampled camera stands where the exported camera stands; the camera was left as exported"
        )
    else:
        node = scene.camera()
        if node is not None:
            for pin, key, convert in (
                ("pos", "pos", lambda p: xform.point(p, scale)),
                ("target", "target", lambda p: xform.point(p, scale)),
                ("up", "up", xform.direction),
            ):
                pin_n = scene.pin_node(node, pin)
                if pin_n is not None:
                    values = [list(convert(p)) + [0.0] for p in cam[key]]
                    scene.set_track(pin_n, "value", times, [values])
        fov = cam.get("fov") or []
        if fov and max(fov) - min(fov) > 1e-3:
            report["warnings"].append(
                f"camera field of view changes ({min(fov):.3f} to {max(fov):.3f} degrees) and is not baked"
            )

    # instances
    nodes = samples.get("nodes", [])
    pairs, unmatched = match_instances(scene, nodes, scale, tol)
    scatters = scene.scatters()
    animated_scatters = animated_instances = 0
    for s, sc in enumerate(scatters):
        track = scene.track(sc, "transforms")
        if track is None:
            continue
        picks = [pairs.get((s, e)) for e in range(track.elements)]
        if not any(p is not None and nodes[p]["tm"] is not None for p in picks):
            continue
        data: list[list[list[float]]] = []
        for e, p in enumerate(picks):
            if p is not None and nodes[p]["tm"] is not None:
                data.append([xform.matrix(tm, scale) for tm in nodes[p]["tm"]])
                animated_instances += 1
            else:
                data.append([track.data[e][0]] * len(times))
        scene.set_track(sc, "transforms", times, data, array=True)
        animated_scatters += 1
    total = sum((scene.track(sc, "transforms").elements if scene.track(sc, "transforms") else 0) for sc in scatters)
    used = set(pairs.values())
    report["instances"] = {
        "total": total,
        "matched": len(pairs),
        "unmatched": len(unmatched),
        "animated": animated_instances,
        "on_pivot_offset_nodes": sum(1 for i in used if nodes[i].get("pivot_offset")),
    }
    report["scatters_animated"] = animated_scatters
    report["unmatched_instances"] = [f"{name}[{e}]" for name, e in unmatched[:20]]
    static = set(scene.static_objects())
    report["static_objects"] = len(static)
    report["max_nodes_unused"] = [
        n["name"] for i, n in enumerate(nodes)
        if i not in used and n["name"] not in static
    ][:20]
    stuck = [
        n["name"] for i, n in enumerate(nodes)
        if i not in used and n["name"] in static and n["tm"] is not None
    ]
    if stuck:
        report["warnings"].append(
            f"{len(stuck)} moving object(s) are merged into the export's static mesh and stay where they "
            f"were at the export frame: {', '.join(stuck[:6])}"
        )
    if unmatched:
        report["warnings"].append(
            f"{len(unmatched)} instance(s) match no visible Max node and keep their exported transform; "
            "the scene may have changed since the export"
        )
    odd = _moving_groups(nodes, scale, tol)
    if odd:
        report["warnings"].append(
            f"{len(odd)} group(s) of nodes share a transform at the export frame but move differently; "
            f"which instance gets which motion is arbitrary there, e.g. {', '.join(odd[0][:4])}"
        )

    scene.save(out_path)
    manifest = {k: report[k] for k in ("source", "frames", "samples", "fps", "camera")}
    manifest["start_frame"] = frames[0]
    manifest["max_file"] = samples.get("max_file")
    with open(out_path + ".json", "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1)
    return report


def format_report(r: dict[str, Any]) -> str:
    i = r["instances"]
    lines = [
        f"{r['out']}",
        f"  frames {r['frames'][0]:g}-{r['frames'][1]:g} ({r['samples']} samples at {r['fps']:g} fps); "
        f"time 0 is frame {r['frames'][0]:g}",
        f"  camera: {r['camera'] or 'not baked'}",
        f"  instances: {i['matched']} of {i['total']} matched to Max nodes "
        f"({i['on_pivot_offset_nodes']} on nodes with a pivot offset), {i['animated']} animated "
        f"in {r['scatters_animated']} scatter(s)",
    ]
    if r.get("static_objects"):
        lines.append(f"  {r['static_objects']} object(s) are merged into the static mesh and have no transform to bake")
    if r["unmatched_instances"]:
        lines.append("  unmatched: " + ", ".join(r["unmatched_instances"]))
    for w in r["warnings"]:
        lines.append(f"  WARNING: {w}")
    return "\n".join(lines)
