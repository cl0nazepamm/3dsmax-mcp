"""Compare 3ds Max vs Octane Standalone scenes, or two .ocs exports.

Covers: materials (name, type, main pins), lights (type, power, color, transform),
camera (position, target, fov), and render target (resolution, kernel, samples).
Reuses _ocs.diff for export-vs-export comparison.
"""

from __future__ import annotations

import math
from typing import Any, Optional, Sequence

from . import _ocs as ocs_mod


def _vec_close(a: Optional[Sequence[float]], b: Optional[Sequence[float]], tol: float = 1e-2) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if len(a) != len(b):
        return False
    return all(abs(float(x) - float(y)) <= tol * max(1.0, abs(float(x)), abs(float(y))) for x, y in zip(a, b))


def _num_close(a: Any, b: Any, tol: float = 1e-2) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    return abs(fa - fb) <= tol * max(1.0, abs(fa), abs(fb))


def _strip_prefix(name: str, prefixes: tuple[str, ...]) -> str:
    for p in prefixes:
        if name.startswith(p):
            return name[len(p):]
    return name


def _compare_render_target(max_rt: dict[str, Any], oct_rt: dict[str, Any]) -> dict[str, Any]:
    diffs: list[dict[str, Any]] = []
    if max_rt.get("resolution") and oct_rt.get("resolution"):
        if list(max_rt["resolution"]) != list(oct_rt["resolution"]):
            diffs.append({"field": "resolution", "max": max_rt["resolution"], "octane": oct_rt["resolution"]})
    if max_rt.get("max_samples") is not None and oct_rt.get("max_samples") is not None:
        if int(max_rt["max_samples"]) != int(oct_rt["max_samples"]):
            diffs.append({"field": "max_samples", "max": max_rt["max_samples"], "octane": oct_rt["max_samples"]})
    if max_rt.get("kernel") and oct_rt.get("kernel"):
        if str(max_rt["kernel"]).lower() != str(oct_rt["kernel"]).lower():
            diffs.append({"field": "kernel", "max": max_rt["kernel"], "octane": oct_rt["kernel"]})
    return {"max": max_rt, "octane": oct_rt, "diffs": diffs}


def _compare_camera(max_cam: Optional[dict[str, Any]], oct_cam: Optional[dict[str, Any]]) -> dict[str, Any]:
    diffs: list[dict[str, Any]] = []
    if not max_cam and not oct_cam:
        return {"max": None, "octane": None, "diffs": []}
    if not max_cam or not oct_cam:
        diffs.append({"field": "presence", "max": bool(max_cam), "octane": bool(oct_cam)})
        return {"max": max_cam, "octane": oct_cam, "diffs": diffs}
    for key in ("position", "target"):
        if not _vec_close(max_cam.get(key), oct_cam.get(key), tol=1e-2):
            diffs.append({"field": key, "max": max_cam.get(key), "octane": oct_cam.get(key)})
    if max_cam.get("fov") is not None and oct_cam.get("fov") is not None:
        if not _num_close(max_cam["fov"], oct_cam["fov"], tol=5e-2):
            diffs.append({"field": "fov", "max": max_cam["fov"], "octane": oct_cam["fov"]})
    return {"max": max_cam, "octane": oct_cam, "diffs": diffs}


def _compare_materials(
    max_mats: list[dict[str, Any]],
    oct_mats: list[dict[str, Any]],
) -> dict[str, Any]:
    max_by_name = {str(m.get("name") or ""): m for m in max_mats if m.get("name")}
    oct_by_name: dict[str, dict[str, Any]] = {}
    for m in oct_mats:
        raw = str(m.get("name") or "")
        if not raw:
            continue
        norm = _strip_prefix(raw, ("mtl-",))
        oct_by_name[norm] = m

    only_max = sorted(n for n in max_by_name if n not in oct_by_name)
    only_oct = sorted(n for n in oct_by_name if n not in max_by_name)
    matched: list[str] = []
    diffs: list[dict[str, Any]] = []

    for name in sorted(set(max_by_name) & set(oct_by_name)):
        matched.append(name)
        mm = max_by_name[name]
        om = oct_by_name[name]
        mpins = mm.get("pins") or {}
        opins = om.get("pins") or {}
        for pin in ("albedo", "diffuse", "roughness", "metallic", "ior", "opacity"):
            mv = mpins.get(pin)
            ov = opins.get(pin)
            if mv is None or ov is None:
                continue
            if isinstance(mv, list) and isinstance(ov, list):
                if not _vec_close(mv[:3], ov[:3], tol=2e-2):
                    diffs.append({"material": name, "pin": pin, "max": mv[:3], "octane": ov[:3]})
            elif not _num_close(mv, ov, tol=2e-2):
                diffs.append({"material": name, "pin": pin, "max": mv, "octane": ov})

    return {
        "max_count": len(max_by_name),
        "octane_count": len(oct_by_name),
        "matched": matched,
        "only_in_max": only_max,
        "only_in_octane": only_oct,
        "diffs": diffs,
    }


def _compare_lights(
    max_lights: list[dict[str, Any]],
    oct_lights: list[dict[str, Any]],
) -> dict[str, Any]:
    max_by_name = {str(l.get("name") or ""): l for l in max_lights if l.get("name")}
    oct_by_name: dict[str, dict[str, Any]] = {}
    for l in oct_lights:
        raw = str(l.get("name") or "")
        if not raw:
            continue
        norm = _strip_prefix(raw, ("Sct-", "swLgt-", "lgt-"))
        oct_by_name[norm] = l

    only_max = sorted(n for n in max_by_name if n not in oct_by_name)
    only_oct = sorted(n for n in oct_by_name if n not in max_by_name)
    matched: list[str] = []
    diffs: list[dict[str, Any]] = []

    for name in sorted(set(max_by_name) & set(oct_by_name)):
        matched.append(name)
        ml = max_by_name[name]
        ol = oct_by_name[name]
        if ml.get("position") is not None and ol.get("position") is not None:
            if not _vec_close(ml["position"], ol["position"], tol=2e-2):
                diffs.append({"light": name, "field": "position", "max": ml["position"], "octane": ol["position"]})
        if ml.get("power") is not None and ol.get("power") is not None:
            if not _num_close(ml["power"], ol["power"], tol=5e-2):
                diffs.append({"light": name, "field": "power", "max": ml["power"], "octane": ol["power"]})
        if ml.get("color") is not None and ol.get("color") is not None:
            if not _vec_close(ml["color"], ol["color"], tol=2e-2):
                diffs.append({"light": name, "field": "color", "max": ml["color"], "octane": ol["color"]})

    return {
        "max_count": len(max_by_name),
        "octane_count": len(oct_by_name),
        "matched": matched,
        "only_in_max": only_max,
        "only_in_octane": only_oct,
        "diffs": diffs,
    }


def _as_list(val: Any) -> list[dict[str, Any]]:
    return val if isinstance(val, list) else []


def compare_max_and_octane(max_snap: dict[str, Any], oct_snap: dict[str, Any]) -> dict[str, Any]:
    """Compare live Max scene inspection dict against live Octane scene inspection dict."""
    rt_cmp = _compare_render_target(max_snap.get("render_target") or {}, oct_snap.get("render_target") or {})
    cam_cmp = _compare_camera(max_snap.get("camera"), oct_snap.get("camera"))
    mat_cmp = _compare_materials(_as_list(max_snap.get("materials")), _as_list(oct_snap.get("materials")))
    lgt_cmp = _compare_lights(_as_list(max_snap.get("lights")), _as_list(oct_snap.get("lights")))

    total = (
        len(rt_cmp["diffs"])
        + len(cam_cmp["diffs"])
        + len(mat_cmp["diffs"]) + len(mat_cmp["only_in_max"]) + len(mat_cmp["only_in_octane"])
        + len(lgt_cmp["diffs"]) + len(lgt_cmp["only_in_max"]) + len(lgt_cmp["only_in_octane"])
    )
    return {
        "mode": "max_vs_octane",
        "in_sync": total == 0,
        "total_diffs": total,
        "render_target": rt_cmp,
        "camera": cam_cmp,
        "materials": mat_cmp,
        "lights": lgt_cmp,
    }


def compare_exports(path_a: str, path_b: str) -> dict[str, Any]:
    """Compare two .ocs export files using PowerOCS diff."""
    d = ocs_mod.diff(path_a, path_b)
    total = len(d["added"]) + len(d["removed"]) + len(d["changed"])
    return {
        "mode": "export_vs_export",
        "path_a": path_a,
        "path_b": path_b,
        "in_sync": total == 0,
        "total_diffs": total,
        "added": d["added"],
        "removed": d["removed"],
        "changed": [
            {"node": node, "what": what, "before": before, "after": after}
            for node, what, before, after in d["changed"]
        ],
        "summary": ocs_mod.format_diff(d),
    }


def dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))
