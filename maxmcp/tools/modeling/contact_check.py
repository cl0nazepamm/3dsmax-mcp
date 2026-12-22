"""Read-only contact, gap and interpenetration check between mesh nodes."""
from __future__ import annotations

import sys
import time
from typing import Any

from ._contact_check import (DEFAULT_TIME_BUDGET_S, build_script, parse_report, script_for_meshes, sdk_report,
                             validate_args)
from ...server import client, mcp


def _with_sdk(names: list[str], against: list[str], tolerance: float, near_gap: float, max_pairs: int, max_faces: int,
              budget: float, include_separate: bool, limit: int) -> dict[str, Any] | None:
    """The check by sdk.contacts, inside 3ds Max; None where the script has to answer (a missing or shared name)."""
    sdk = sys.modules.get("_mx")
    if sdk is None:
        return None
    started = time.perf_counter()
    try:
        if names:
            nodes, others = [sdk.nodes[name] for name in names], [sdk.nodes[name] for name in against]
        else:
            found = client.send_command(script_for_meshes()).get("result", "")
            nodes, others = [sdk.nodes[int(handle)] for handle in str(found).split()], []
    except (sdk.MaxError, ValueError):
        return None
    if len({node.handle for node in nodes + others}) < 2:
        return None
    try:
        report = sdk.contacts(nodes, others or None, tolerance=tolerance, near_gap=near_gap,
                              include_separate=include_separate, max_faces=max_faces, time_budget=budget,
                              max_pairs=max_pairs)
    except sdk.BadParam as exc:
        raise ValueError(str(exc)) from None
    checked = len({node.handle for node in nodes + others}) - len(report["skipped"])
    units = str(client.send_command("units.SystemType as string").get("result", ""))
    return sdk_report(sdk, report, checked, units, round((time.perf_counter() - started) * 1000), include_separate, limit)


@mcp.tool()
def contact_check(
    names: list[str] | None = None,
    against: list[str] | None = None,
    tolerance: float = 0.0,
    near_gap: float = 0.0,
    include_separate: bool = False,
    limit: int = 50,
    max_pairs: int = 200,
    max_faces: int = 200000,
    time_budget_s: float = DEFAULT_TIME_BUDGET_S,
) -> dict[str, Any]:
    """Find meshes that pass through each other, touch, or float just short of contact.

    Scope: `names` checks those nodes pairwise. `names` + `against` checks each
    name only against the `against` nodes (e.g. all legs against the floor and
    seat); a node in both is checked against the others. With neither, the current
    selection is used, or all visible geometry with fewer than two nodes selected. Only pairs
    whose world bounding boxes come within near_gap are measured.

    Named nodes that are not meshes (group heads, dummies, shapes, lights),
    empty meshes and meshes over max_faces are returned in `skipped` with a
    reason and a warning; missing or ambiguous names still fail. At least two
    meshes must remain, with one in `names` and one in `against` when `against`
    is used.

    time_budget_s (1-300) bounds the run. Pairs are measured fewest faces
    first; when time runs out the result has complete=false, pairs_measured
    below candidate_pairs and a warning. Unmeasured pairs are unchecked, not clear.

    Status per pair, most severe first:
      penetrating  - part of one lies inside the other closed mesh deeper than tolerance
                     (a vertex, a face center, or a duplicate left in place)
      intersecting - surfaces cross with no vertex inside (thin parts, open meshes)
      touching     - closest vertex within tolerance of the other surface; parts set
                     against each other, flush sides included
      near_gap     - clearance above tolerance but within near_gap (floating parts)
      separate     - hidden unless include_separate=true

    depth is a lower bound (deepest inside vertex to surface); gap is an upper
    bound (vertex to surface). Both in scene units, world space, evaluated
    meshes with modifiers. tolerance defaults to 0.1 mm and near_gap to 10 mm,
    converted to scene units. Points are world positions to aim a camera or
    inspect_mesh at. An open mesh has no inside, so a part piercing it reports
    intersecting; its own vertices can still sit inside a closed part and report
    penetrating. Read only; the scene is not changed.
    """
    names_l, against_l, tol, near, max_pairs, max_faces, budget = validate_args(
        names, against, tolerance, near_gap, max_pairs, max_faces, time_budget_s)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be an integer from 1 to 500")
    report = _with_sdk(names_l, against_l, tol, near, max_pairs, max_faces, budget, include_separate, limit)
    if report is None:
        # The budget is checked between steps, so allow for one slow mesh evaluation past it.
        response = client.send_command(build_script(names_l, against_l, tol, near, max_pairs, max_faces, budget),
                                       timeout=max(client.timeout, budget + 60.0))
        report = parse_report(str(response.get("result", "")), include_separate=include_separate, limit=limit)
    report["notes"] = [
        "depth is sampled at vertices: a coarse mesh can hide a deeper overlap between its vertices.",
        "gap is vertex to surface; edge-to-edge clearance between two coarse meshes can be smaller.",
        "Parent-child and grouped pairs are checked like any other; a leg seated into a seat by design reports penetrating.",
    ]
    return report
