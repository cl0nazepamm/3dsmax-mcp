"""Pairwise contact and interpenetration checks between evaluated meshes.

The MAXScript side measures; this module validates input, builds the script,
parses its line report and classifies each pair. Classification lives here so
it is deterministic and testable without 3ds Max.

Measurements per candidate pair, in world space and scene units:

* ``depth``: the largest distance from a vertex that lies inside the other
  (closed) mesh to that mesh's surface. A lower bound on penetration depth.
  When no vertex is inside, face centers are tested the same way: parts that
  overlap with coplanar faces have every vertex on the other surface.
* ``gap``: the smallest distance from a vertex outside the other mesh to its
  surface. Vertex to surface, so it is an upper bound on the true clearance.
* ``crossings``: edges whose two endpoints are both clear of the other
  surface yet pass through it. Catches meshes that pass through each other with
  no vertex inside, such as two crossing thin plates, and meshes that pierce an
  open surface, which has no inside. Through a closed mesh an edge counts only
  when it runs deeper than the tolerance, so parts set against each other, whose
  edges lie in the shared plane, are touching.

The script runs on Max's main thread, so it stops at a time budget and
reports the pairs it finished, cheapest first. Nodes that cannot be measured
are reported as skipped instead of failing the call.
"""
from __future__ import annotations

import base64
import math
from typing import Any

from ...core.maxscript import node_by_name_expr, safe_string

STATUSES = ("penetrating", "intersecting", "touching", "near_gap", "separate")
SKIP_REASONS = ("not_mesh", "empty_mesh", "face_limit")

DEFAULT_TIME_BUDGET_S = 20.0
MAX_TIME_BUDGET_S = 300.0

_BIG = 1e29  # MAXScript side uses 1e30 as "not measured"
_STOP_REASONS = ("", "time_budget")


def classify(depth: float, crossings: int, gap: float | None, tolerance: float, near_gap: float) -> str:
    """Return one of STATUSES. Penetration wins over contact, contact over gap."""
    if depth > tolerance:
        return "penetrating"
    if crossings > 0:
        return "intersecting"
    if gap is None:
        return "separate"
    if gap <= tolerance:
        return "touching"
    if gap <= near_gap:
        return "near_gap"
    return "separate"


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a nonnegative finite number (0 = automatic)")
    return float(value)


def _names(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{label} must be a list of node names")
    seen: list[str] = []
    for v in value:
        if v not in seen:
            seen.append(v)
    return seen


def validate_args(names: Any, against: Any, tolerance: Any, near_gap: Any,
                  max_pairs: Any, max_faces: Any, time_budget_s: Any = DEFAULT_TIME_BUDGET_S,
                  ) -> tuple[list[str], list[str], float, float, int, int, float]:
    names_l = _names(names, "names")
    against_l = _names(against, "against")
    if against_l and not names_l:
        raise ValueError("against needs names: pass the nodes to test against it")
    tol = _number(tolerance, "tolerance")
    near = _number(near_gap, "near_gap")
    if tol and near and near < tol:
        raise ValueError("near_gap must be at least tolerance")
    for val, label, high in ((max_pairs, "max_pairs", 5000), (max_faces, "max_faces", 2_000_000)):
        if isinstance(val, bool) or not isinstance(val, int) or not 1 <= val <= high:
            raise ValueError(f"{label} must be an integer from 1 to {high}")
    if (isinstance(time_budget_s, bool) or not isinstance(time_budget_s, (int, float))
            or not math.isfinite(time_budget_s) or not 1 <= time_budget_s <= MAX_TIME_BUDGET_S):
        raise ValueError(f"time_budget_s must be a number of seconds from 1 to {MAX_TIME_BUDGET_S:g}")
    return names_l, against_l, tol, near, max_pairs, max_faces, float(time_budget_s)


def _ms_array(names: list[str]) -> str:
    return "#(" + ", ".join(f'"{safe_string(n)}"' for n in names) + ")"


def build_script(names: list[str], against: list[str], tolerance: float, near_gap: float,
                 max_pairs: int, max_faces: int, time_budget_s: float = DEFAULT_TIME_BUDGET_S) -> str:
    """MAXScript that measures candidate pairs and returns a line report.

    Pairs are measured fewest faces first until time_budget_s runs out. Read
    only: no scene node is created, selected, modified or collapsed. The
    evaluated TriMeshes it snapshots are freed on every path.
    """
    return _SCRIPT_TEMPLATE % {
        "resolve": node_by_name_expr("nm", "Node"),
        "names": _ms_array(names),
        "against": _ms_array(against),
        "tol": format(tolerance, ".9g"),
        "near": format(near_gap, ".9g"),
        "max_pairs": max_pairs,
        "max_faces": max_faces,
        "budget_ms": int(round(time_budget_s * 1000)),
    }


def script_for_meshes(fewest: int = 2) -> str:
    """MAXScript that lists the handles of what is checked without names: the selected meshes, or the visible ones
    with fewer than `fewest` nodes selected."""
    return ("(local out = \"\"\n"
            "fn isMesh n = isValidNode n and (isKindOf n GeometryClass) and not (isKindOf n TargetObject) "
            "and (canConvertTo n TriMeshGeometry)\n"
            f"for n in (if selection.count >= {fewest} then selection as array else (for n in geometry where not n.isHiddenInVpt "
            "collect n)) where isMesh n do out += (formattedPrint ((getHandleByAnim n) as integer64) format:\"d\") + \" \"\n"
            "out)")


def sdk_report(sdk: Any, found: Any, checked: int, units: str, elapsed_ms: int, include_separate: bool, limit: int,
               ) -> dict[str, Any]:
    """sdk.contacts' report in the shape parse_report gives."""
    def point(value: Any) -> list[float] | None:
        return None if value is None else [float(part) for part in value]

    pairs = [{"a": row["a"].name, "b": row["b"].name, "a_handle": row["a"].handle, "b_handle": row["b"].handle,
              "status": row["status"], "depth": round(row["depth"], 6),
              "gap": None if row["gap"] is None else round(row["gap"], 6),
              "inside_vertices": row["inside_vertices"], "edge_crossings": row["edge_crossings"],
              "depth_point": point(row["depth_point"]), "gap_point": point(row["gap_point"]),
              "crossing_point": point(row["crossing_point"])} for row in found["pairs"]]
    skipped = [{"name": row["node"].name, "handle": row["node"].handle, "class": row["class"], "reason": row["reason"],
                **({"faces": row["faces"]} if "faces" in row else {})} for row in found["skipped"]]
    measured = sum(found["summary"].values())
    return _report(units, found["tolerance"], found["near_gap"], checked, found["candidate_pairs"], measured,
                   dict(found["summary"]), pairs, [node.name for node in found["open_meshes"]], skipped, elapsed_ms,
                   not found["complete"], limit)


def _point(text: str) -> list[float] | None:
    if not text:
        return None
    parts = text.split(",")
    if len(parts) != 3:
        raise ValueError("bad point")
    point = [float(p) for p in parts]
    if not all(math.isfinite(v) for v in point):
        raise ValueError("non-finite point")
    return point


def _measure(text: str) -> float | None:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise ValueError("invalid distance")
    return None if value >= _BIG else value


def _text(b64: str) -> str:
    return base64.b64decode(b64, validate=True).decode("utf-8")


def _skip_text(entry: dict[str, Any]) -> str:
    if entry["reason"] == "not_mesh":
        return f"{entry['name']} (not mesh geometry: {entry['class']})"
    if entry["reason"] == "empty_mesh":
        return f"{entry['name']} (empty mesh)"
    return f"{entry['name']} ({entry['faces']} faces, over max_faces)"


def parse_report(raw: str, *, include_separate: bool = False, limit: int = 100) -> dict[str, Any]:
    """Parse the MAXScript line report into the tool result."""
    if raw.startswith("__ERROR__|"):
        raise RuntimeError(raw.split("|", 1)[1])
    lines = [ln for ln in raw.replace("\r", "").split("\n") if ln]
    if not lines or not lines[0].startswith("U|"):
        raise RuntimeError("Contact check returned no report")
    try:
        head = lines[0].split("|")
        if len(head) != 9 or lines[-1] != "END" or lines.count("END") != 1:
            raise ValueError("report truncated or malformed")
        tol, near = float(head[1]), float(head[2])
        if not math.isfinite(tol) or not math.isfinite(near) or tol <= 0 or near < tol:
            raise ValueError("invalid thresholds")
        units, node_count, candidates, elapsed = head[3], int(head[4]), int(head[5]), int(head[6])
        measured, stop = int(head[7]), head[8]
        if stop not in _STOP_REASONS:
            raise ValueError(f"unknown stop reason {stop!r}")
        nodes: dict[int, dict[str, Any]] = {}
        pairs: list[dict[str, Any]] = []
        skipped: dict[int, dict[str, Any]] = {}
        complete = False
        seen_pairs: set[tuple[int, int]] = set()
        for line in lines[1:]:
            parts = line.split("|")
            tag = parts[0]
            if tag == "N":
                if len(parts) != 5 or parts[4] not in {"0", "1"} or int(parts[3]) <= 0:
                    raise ValueError("invalid mesh record")
                handle = int(parts[1])
                if handle <= 0 or handle in nodes:
                    raise ValueError("invalid or repeated node")
                nodes[handle] = {
                    "name": _text(parts[2]),
                    "handle": handle,
                    "faces": int(parts[3]),
                    "closed": parts[4] == "1",
                }
            elif tag == "P":
                if len(parts) != 12:
                    raise ValueError("invalid pair record")
                ha, hb = int(parts[1]), int(parts[2])
                pair_key = tuple(sorted((ha, hb)))
                if ha == hb or pair_key in seen_pairs:
                    raise ValueError("invalid or repeated pair")
                seen_pairs.add(pair_key)
                depth = float(parts[3])
                gap = _measure(parts[4])
                if not math.isfinite(depth) or depth < 0 or any(int(p) < 0 for p in parts[5:9]):
                    raise ValueError("invalid measurement")
                inside = int(parts[5]) + int(parts[6])
                crossings = int(parts[7]) + int(parts[8])
                status = classify(depth, crossings, gap, tol, near)
                pairs.append({
                    "a": nodes[ha]["name"], "b": nodes[hb]["name"],
                    "a_handle": ha, "b_handle": hb,
                    "status": status,
                    "depth": round(depth, 6) if depth > 0 else 0.0,
                    "gap": None if gap is None else round(gap, 6),
                    "inside_vertices": inside,
                    "edge_crossings": crossings,
                    "depth_point": _point(parts[9]),
                    "gap_point": _point(parts[10]),
                    "crossing_point": _point(parts[11]),
                })
            elif tag == "S":
                if len(parts) != 6 or parts[3] not in SKIP_REASONS:
                    raise ValueError("invalid skipped record")
                handle, faces = int(parts[1]), int(parts[5])
                if handle <= 0 or handle in skipped:
                    raise ValueError("invalid or repeated skipped node")
                # not_mesh has no mesh to count; the others report the evaluated face count.
                if not {"not_mesh": faces == -1, "empty_mesh": faces == 0, "face_limit": faces > 0}[parts[3]]:
                    raise ValueError("skipped face count does not match its reason")
                skipped[handle] = {
                    "name": _text(parts[2]),
                    "handle": handle,
                    "class": _text(parts[4]),
                    "reason": parts[3],
                    **({"faces": faces} if parts[3] == "face_limit" else {}),
                }
            elif tag == "END":
                complete = True
            else:
                raise ValueError(f"unknown record {tag!r}")
        if not complete or node_count < len(nodes) or node_count < 2 or measured != len(pairs) or elapsed < 0:
            raise ValueError("report counts do not match measurements")
        # A stopped run always leaves pairs unmeasured; a finished one measures every candidate.
        if (measured >= candidates) if stop else (measured != candidates):
            raise ValueError("measured pair count does not match the stop reason")
        if set(nodes) != {h for pair in seen_pairs for h in pair}:
            raise ValueError("unmeasured node record")
        if set(nodes) & set(skipped):
            raise ValueError("node both measured and skipped")
    except (ValueError, IndexError, KeyError, UnicodeError) as exc:
        raise RuntimeError(f"Invalid contact check report: {exc}") from exc

    order = {s: i for i, s in enumerate(STATUSES)}
    pairs.sort(key=lambda p: (order[p["status"]], -p["depth"], p["gap"] if p["gap"] is not None else math.inf))
    summary = {s: sum(1 for p in pairs if p["status"] == s) for s in STATUSES}
    shown = [p for p in pairs if include_separate or p["status"] != "separate"]
    return _report(units, tol, near, node_count, candidates, measured, summary, shown,
                   [n["name"] for n in nodes.values() if not n["closed"]], list(skipped.values()), elapsed, bool(stop), limit)


def _report(units: str, tol: float, near: float, node_count: int, candidates: int, measured: int,
            summary: dict[str, int], shown: list[dict[str, Any]], open_nodes: list[str], skipped_l: list[dict[str, Any]],
            elapsed: int, stop: bool, limit: int) -> dict[str, Any]:
    """The tool's result, with a warning for whatever was left unchecked."""
    warnings: list[str] = []
    if stop:
        warnings.append(
            f"Time budget ran out after {elapsed} ms: measured {measured} of {candidates} candidate pairs, "
            "fewest faces first. The other pairs were not checked; raise time_budget_s or narrow names/against.")
    if skipped_l:
        shown_skips = ", ".join(_skip_text(s) for s in skipped_l[:10])
        more = f" and {len(skipped_l) - 10} more" if len(skipped_l) > 10 else ""
        warnings.append(f"Skipped {len(skipped_l)} node(s) that cannot be measured: {shown_skips}{more}.")
    return {
        "units": units,
        "tolerance": tol,
        "near_gap": near,
        "nodes_checked": node_count,
        "candidate_pairs": candidates,
        "pairs_measured": measured,
        "summary": summary,
        "pairs": shown[:limit],
        "pairs_truncated": max(0, len(shown) - limit),
        "open_meshes": open_nodes,
        "skipped": skipped_l,
        "elapsed_ms": elapsed,
        "complete": not stop,
        "warnings": warnings,
    }


# MAXScript. %% escapes a literal percent for Python formatting.
_SCRIPT_TEMPLATE = r'''(
    -- odd number of distinct surface hits along a ray = point is inside
    fn ccOddHits rm p dir eps = (
        local n = rm.intersectRay p dir true
        local ds = for i = 1 to n collect (rm.getHitDist i)
        ds = for d in ds where d > eps collect d
        sort ds
        local cnt = 0, last = -1e30
        for d in ds do (if (d - last) > eps do (cnt += 1; last = d))
        (mod cnt 2) == 1
    )
    -- An edge clear of a closed B at both ends passes through it only when a point
    -- between two hits is inside and deeper than tol: the edges of parts set against
    -- each other meet the surface and never leave it. An open B has no inside.
    fn ccThrough p1 p2 rmB mpB closedB tol eps dirs = (
        local n = rmB.intersectSegment p1 p2 true
        local entry = undefined
        if n > 0 do (
            local ds = for i = 1 to n collect (rmB.getHitDist i)
            sort ds
            if not closedB then entry = ds[1] else (
                local dir = normalize (p2 - p1)
                for i = 1 to ds.count - 1 while entry == undefined do if ds[i + 1] - ds[i] > 2 * tol do (
                    local p = p1 + dir * ((ds[i] + ds[i + 1]) / 2.0)
                    local d = if (mpB.closestFace p doubleSided:true) then mpB.getHitDist() else 0.0
                    if d > tol and (ccOddHits rmB p dirs[1] eps) and (ccOddHits rmB p dirs[2] eps) do entry = ds[i]
                )
            )
        )
        entry
    )
    fn ccBoxOverlap a b pad = (
        a[1].x - pad <= b[2].x and b[1].x - pad <= a[2].x and \
        a[1].y - pad <= b[2].y and b[1].y - pad <= a[2].y and \
        a[1].z - pad <= b[2].z and b[1].z - pad <= a[2].z
    )
    -- timeStamp() counts milliseconds since midnight, so a run past midnight wraps once
    fn ccElapsed t0 = (local d = timeStamp() - t0; if d < 0 then d + 86400000 else d)
    -- vertices and edges of mesh A measured against the surface of B; undefined when
    -- the time budget runs out, since a partly measured pair cannot be classified
    -- A solid whose faces all lie in B's: a duplicate left in place. Halfway through A
    -- under one of its faces is inside both when the two share volume.
    fn ccMiddle mA rmA fi eps tol dirs = (
        local c = meshop.getFaceCenter mA fi, dir = -(getFaceNormal mA fi)
        local n = rmA.intersectRay c dir true
        local far = 1e30
        for i = 1 to n do (local d = rmA.getHitDist i; if d > tol and d < far do far = d)
        if far > 1e29 then undefined else (
            local p = c + dir * (far / 2.0)
            if (ccOddHits rmA p dirs[1] eps) and (ccOddHits rmA p dirs[2] eps) then p else undefined
        )
    )
    fn ccOneWay mA rmA closedA bbB rmB mpB closedB tol near eps t0 budget = (
        local nv = getNumVerts mA
        local dist = #(), inside = #(), tested = #()
        if nv > 0 do (dist[nv] = undefined; inside[nv] = false; tested[nv] = undefined)
        local minGap = 1e30, maxDepth = 0.0, nInside = 0
        local gapPt = undefined, depthPt = undefined
        local late = false
        local dirs = #(normalize [0.5773502, 0.5812310, 0.5733181], normalize [-0.6112, 0.2317, 0.7567])
        for i = 1 to nv while not late do (
            if (mod i 256) == 0 do late = (ccElapsed t0) > budget
            local p = getVert mA i
            inside[i] = false
            if p.x >= bbB[1].x - near and p.x <= bbB[2].x + near and p.y >= bbB[1].y - near and p.y <= bbB[2].y + near and p.z >= bbB[1].z - near and p.z <= bbB[2].z + near do (
                local d = if (mpB.closestFace p doubleSided:true) then mpB.getHitDist() else 1e30
                dist[i] = d
                local isIn = false
                if closedB and d > tol and p.x > bbB[1].x and p.x < bbB[2].x and p.y > bbB[1].y and p.y < bbB[2].y and p.z > bbB[1].z and p.z < bbB[2].z do (
                    isIn = (ccOddHits rmB p dirs[1] eps) and (ccOddHits rmB p dirs[2] eps)
                )
                inside[i] = isIn
                if isIn then (
                    nInside += 1
                    if d > maxDepth do (maxDepth = d; depthPt = p)
                ) else (
                    if d < minGap do (minGap = d; gapPt = p)
                )
            )
        )
        -- No vertex inside: overlapping parts whose faces are coplanar (two boxes
        -- sharing their side planes) put every vertex ON the other surface and every
        -- edge IN it, so neither test above sees the overlap. Face centers do.
        if nInside == 0 and closedB do (
            local tries = 0
            for fi = 1 to (getNumFaces mA) while not late do (
                if (mod fi 256) == 0 do late = (ccElapsed t0) > budget
                local f = getFace mA fi
                local p = ((getVert mA (f.x as integer)) + (getVert mA (f.y as integer)) + (getVert mA (f.z as integer))) / 3.0
                if p.x > bbB[1].x and p.x < bbB[2].x and p.y > bbB[1].y and p.y < bbB[2].y and p.z > bbB[1].z and p.z < bbB[2].z do (
                    local d = if (mpB.closestFace p doubleSided:true) then mpB.getHitDist() else 1e30
                    if d > tol and (ccOddHits rmB p dirs[1] eps) and (ccOddHits rmB p dirs[2] eps) do (
                        nInside += 1
                        if d > maxDepth do (maxDepth = d; depthPt = p)
                    )
                )
                if closedA and tries < 32 and nInside == 0 and p.x >= bbB[1].x - tol and p.x <= bbB[2].x + tol and p.y >= bbB[1].y - tol and p.y <= bbB[2].y + tol and p.z >= bbB[1].z - tol and p.z <= bbB[2].z + tol do (
                    if (mpB.closestFace p doubleSided:true) and mpB.getHitDist() <= tol do (
                        tries += 1
                        local q = ccMiddle mA rmA fi eps tol dirs
                        if q != undefined do (
                            local d = if (mpB.closestFace q doubleSided:true) then mpB.getHitDist() else 0.0
                            if d > tol and (ccOddHits rmB q dirs[1] eps) and (ccOddHits rmB q dirs[2] eps) do (
                                nInside += 1
                                if d > maxDepth do (maxDepth = d; depthPt = q)
                            )
                        )
                    )
                )
            )
        )
        local nCross = 0, crossPt = undefined
        for fi = 1 to (getNumFaces mA) while not late do (
            if (mod fi 256) == 0 do late = (ccElapsed t0) > budget
            local f = getFace mA fi
            local ids = #(f.x as integer, f.y as integer, f.z as integer)
            for k = 1 to 3 do (
                local i1 = ids[k], i2 = ids[(mod k 3) + 1]
                -- unmeasured endpoints lie outside B's padded box, so they are clear of B
                local d1 = dist[i1], d2 = dist[i2]
                if (d1 == undefined or d1 > tol) and (d2 == undefined or d2 > tol) and not inside[i1] and not inside[i2] do (
                    local p1 = getVert mA i1, p2 = getVert mA i2
                    if (amin p1.x p2.x) <= bbB[2].x and (amax p1.x p2.x) >= bbB[1].x and (amin p1.y p2.y) <= bbB[2].y and (amax p1.y p2.y) >= bbB[1].y and (amin p1.z p2.z) <= bbB[2].z and (amax p1.z p2.z) >= bbB[1].z do (
                        -- Both faces of a shared edge give the same answer above, so only
                        -- edges that reach this point need deduplicating. Boundary edges
                        -- occur once; winding is not a deduplication key.
                        local lo = amin i1 i2, hi = amax i1 i2
                        local seen = tested[lo], fresh = true
                        if seen == undefined then (tested[lo] = #(hi)) else if (findItem seen hi) == 0 then (append seen hi) else (fresh = false)
                        local entry = if fresh then ccThrough p1 p2 rmB mpB closedB tol eps dirs else undefined
                        if entry != undefined do (
                            nCross += 1
                            if crossPt == undefined do crossPt = p1 + (normalize (p2 - p1)) * entry
                        )
                    )
                )
            )
        )
        if late then undefined else #(minGap, gapPt, maxDepth, depthPt, nInside, nCross, crossPt)
    )
    fn ccP p = if p == undefined then "" else (formattedPrint p.x format:".7g") + "," + (formattedPrint p.y format:".7g") + "," + (formattedPrint p.z format:".7g")
    fn ccG v = formattedPrint v format:".7g"
    fn ccH n = formattedPrint ((getHandleByAnim n) as integer64) format:"d"
    fn ccB64 s = (dotNetClass "System.Convert").ToBase64String ((dotNetClass "System.Text.Encoding").UTF8.GetBytes s)
    fn ccIsMesh n = isValidNode n and (isKindOf n GeometryClass) and not (isKindOf n TargetObject) and (canConvertTo n TriMeshGeometry)
    -- Missing and ambiguous names fail the call; nodes that are not meshes are skipped later.
    fn ccResolve nm = %(resolve)s
    fn ccSkipText skipN skipR = (
        local s = ""
        for k = 1 to (amin skipN.count 10) do s += (if k == 1 then "; skipped " else ", ") + skipN[k].name + " (" + skipR[k] + ")"
        if skipN.count > 10 do s += ", ..."
        s
    )
    fn ccNeedMeshes nA nB nAll againstMode skipN skipR = (
        if againstMode then (
            if nA < 1 do throw ("No mesh node left in names to check against the against nodes" + (ccSkipText skipN skipR))
            if nB < 1 do throw ("No mesh node left in against to check names against" + (ccSkipText skipN skipR))
        )
        if nAll < 2 do throw ("Need at least two mesh nodes (pass names, select nodes, or leave both empty for all visible geometry)" + (ccSkipText skipN skipR))
    )
    -- ray and closest-face grids for one node, built when a measured pair first needs them
    fn ccPrep n m nf bbMin rms mps idx = (
        local rm = RayMeshGridIntersect()
        rms[idx] = rm
        rm.Initialize (amax 10 (amin 100 ((ceil ((nf / 2.0) ^ (1.0/3.0))) as integer)))
        rm.addNode n
        rm.buildGrid()
        local mp = MeshProjIntersect()
        mps[idx] = mp
        mp.setNode n
        mp.build()
        -- Initialize ClosestFace; ignore this ray result and use rm for rays.
        mp.intersectRay (bbMin - [1,1,1]) [1,0,0] doubleSided:true
        (meshop.getOpenEdges m).numberSet == 0
    )
    fn ccByCost a b cost: = (local d = cost[a] - cost[b]; if d != 0 then d else a - b)

    local meshes = #(), rms = #(), mps = #()
    local result = undefined
    try (
        local t0 = timeStamp()
        local budget = %(budget_ms)s
        -- Whole numbers format as Integer literals, which formattedPrint misreads.
        local tol = %(tol)s as float
        local near = %(near)s as float
        if tol <= 0 do tol = units.decodeValue "0.1mm"
        if near <= 0 do near = units.decodeValue "10mm"
        if near < tol do near = tol
        local eps = tol * 0.01
        local namesIn = %(names)s
        local againstIn = %(against)s
        local againstMode = againstIn.count > 0
        local setA = #(), setB = #()
        if namesIn.count > 0 then (
            setA = for nm in namesIn collect ccResolve nm
            setB = for nm in againstIn collect ccResolve nm
        ) else if selection.count > 1 then (
            setA = for n in selection where ccIsMesh n collect n
        ) else (
            setA = for n in geometry where not n.isHiddenInVpt and ccIsMesh n collect n
        )
        local uniqueNodes = #()
        for n in setA + setB do appendIfUnique uniqueNodes n
        -- Named group heads, dummies, shapes and lights are reported, not measured.
        local skipN = #(), skipR = #(), skipF = #()
        for n in uniqueNodes where not (ccIsMesh n) do (append skipN n; append skipR "not_mesh"; append skipF -1)
        -- A node may be in both sets: it is checked against the others, never itself.
        local nodes = for n in uniqueNodes where ccIsMesh n collect n
        local inA = for n in nodes collect ((findItem setA n) > 0)
        local inB = for n in nodes collect ((findItem setB n) > 0)
        local count = #(0, 0)
        for i = 1 to nodes.count do (if inA[i] do count[1] += 1; if inB[i] do count[2] += 1)
        ccNeedMeshes count[1] count[2] nodes.count againstMode skipN skipR
        if nodes.count > 2000 do throw "Too many nodes; narrow names/against to at most 2000 nodes"
        local bbs = for n in nodes collect #(n.min, n.max)
        -- candidate pairs by padded world bounding boxes
        local pairsI = #(), pairsJ = #()
        for i = 1 to nodes.count do for j = i + 1 to nodes.count do (
            local wanted = not againstMode or (inA[i] and inB[j]) or (inB[i] and inA[j])
            if wanted and (ccBoxOverlap bbs[i] bbs[j] near) do (
                if pairsI.count >= %(max_pairs)s do throw "Too many candidate pairs; narrow names/against or raise max_pairs"
                append pairsI i; append pairsJ j
            )
        )
        local used = #{}
        for k = 1 to pairsI.count do (used[pairsI[k]] = true; used[pairsJ[k]] = true)
        -- An empty mesh has an inverted world box and so no candidate pair; check it too.
        for i = 1 to nodes.count where bbs[i][1].x > bbs[i][2].x do used[i] = true
        local valid = #{1..nodes.count}, faces = #(), closed = #()
        rms[nodes.count] = undefined; mps[nodes.count] = undefined
        local late = false
        for i in used while not late do (
            if (ccElapsed t0) > budget then (late = true) else (
                local m = snapshotAsMesh nodes[i]
                meshes[i] = m
                local nf = if m == undefined then 0 else getNumFaces m
                faces[i] = nf
                if nf == 0 or nf > %(max_faces)s do (
                    if m != undefined do (delete m; meshes[i] = undefined)
                    valid[i] = false
                    append skipN nodes[i]; append skipR (if nf == 0 then "empty_mesh" else "face_limit"); append skipF nf
                )
            )
        )
        local keep = for k = 1 to pairsI.count where valid[pairsI[k]] and valid[pairsJ[k]] collect k
        pairsI = for k in keep collect pairsI[k]
        pairsJ = for k in keep collect pairsJ[k]
        count = #(0, 0)
        for i in valid do (if inA[i] do count[1] += 1; if inB[i] do count[2] += 1)
        ccNeedMeshes count[1] count[2] valid.numberSet againstMode skipN skipR
        local measured = 0, reported = #{}
        local ss = stringStream ""
        if not late do (
            -- Fewest faces first, so a run cut short by the budget still covers most pairs.
            local cost = for k = 1 to pairsI.count collect faces[pairsI[k]] + faces[pairsJ[k]]
            local order = for k = 1 to pairsI.count collect k
            qsort order ccByCost cost:cost
            for k in order while not late do (
                local i = pairsI[k], j = pairsJ[k]
                late = (ccElapsed t0) > budget
                if not late do (
                    if rms[i] == undefined do closed[i] = ccPrep nodes[i] meshes[i] faces[i] bbs[i][1] rms mps i
                    if rms[j] == undefined do closed[j] = ccPrep nodes[j] meshes[j] faces[j] bbs[j][1] rms mps j
                    local ab = ccOneWay meshes[i] rms[i] closed[i] bbs[j] rms[j] mps[j] closed[j] tol near eps t0 budget
                    local ba = if ab == undefined then undefined else ccOneWay meshes[j] rms[j] closed[j] bbs[i] rms[i] mps[i] closed[i] tol near eps t0 budget
                    if ba == undefined then (late = true) else (
                        measured += 1
                        reported[i] = true; reported[j] = true
                        local useAB = ab[3] >= ba[3]
                        local gapAB = ab[1] <= ba[1]
                        format "P|%%|%%|%%|%%|%%|%%|%%|%%|%%|%%|%%\n" (ccH nodes[i]) (ccH nodes[j]) \
                            (ccG (amax ab[3] ba[3])) (ccG (amin ab[1] ba[1])) ab[5] ba[5] ab[6] ba[6] \
                            (ccP (if useAB then ab[4] else ba[4])) (ccP (if gapAB then ab[2] else ba[2])) \
                            (ccP (if ab[7] != undefined then ab[7] else ba[7])) to:ss
                    )
                )
            )
        )
        local hs = stringStream ""
        for i in reported do format "N|%%|%%|%%|%%\n" (ccH nodes[i]) (ccB64 nodes[i].name) faces[i] (if closed[i] then 1 else 0) to:hs
        for k = 1 to skipN.count do format "S|%%|%%|%%|%%|%%\n" (ccH skipN[k]) (ccB64 skipN[k].name) skipR[k] (ccB64 ((classOf skipN[k]) as string)) skipF[k] to:hs
        local stop = if late and measured < pairsI.count then "time_budget" else ""
        result = "U|" + (ccG tol) + "|" + (ccG near) + "|" + (units.SystemType as string) + "|" + valid.numberSet as string + "|" + pairsI.count as string + "|" + (ccElapsed t0) as string + "|" + measured as string + "|" + stop + "\n" + (hs as string) + (ss as string) + "END\n"
    ) catch (
        result = "__ERROR__|" + (getCurrentException() as string)
    )
    for m in meshes where m != undefined do try (delete m) catch ()
    for r in rms where r != undefined do try (r.free()) catch ()
    for r in mps where r != undefined do try (r.free()) catch ()
    result
)'''
