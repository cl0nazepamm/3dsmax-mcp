"""3-way incremental sync for OCS links: base (last sent), Max now, and Octane now.

For each Max change relative to base:
  - If Octane still matches base -> safe to apply.
  - If Octane differs from base (and differs from Max) -> conflict: report and preserve Octane's value.
  - Added Max nodes are imported; removed Max nodes are reported and removed only when remove=True.
  - Operations are non-atomic: one conflict or skipped item never blocks the others.
"""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any, Optional

from . import _ocs as ocs_mod


def _parse_floats(text: Any) -> Optional[list[float]]:
    if isinstance(text, list):
        try:
            return [float(x) for x in text]
        except (TypeError, ValueError):
            return None
    if not isinstance(text, str):
        return None
    parts = text.split()
    if not parts:
        return None
    try:
        return [float(p) for p in parts]
    except ValueError:
        return None


def values_equal(a: Any, b: Any, tol: float = 1e-4) -> bool:
    """Compare two flattened OCS raw values with float tolerance."""
    if a == b:
        return True
    fa = _parse_floats(a)
    fb = _parse_floats(b)
    if fa is not None and fb is not None and len(fa) == len(fb):
        return all(abs(x - y) <= tol * max(1.0, abs(x), abs(y)) for x, y in zip(fa, fb))
    return False


def _node_key_map(scene: ocs_mod.Scene) -> tuple[dict[tuple[str, str], ET.Element], list[tuple[str, str]]]:
    """Map unique (name, type_id) -> element for top-level nodes; list any ambiguous duplicates."""
    counts: Counter = Counter()
    nodes = scene.top_nodes()
    for n in nodes:
        counts[(n.get("name") or "", n.get("type") or "")] += 1
    unique: dict[tuple[str, str], ET.Element] = {}
    ambiguous: list[tuple[str, str]] = []
    for n in nodes:
        k = (n.get("name") or "", n.get("type") or "")
        if counts[k] > 1:
            if k not in ambiguous:
                ambiguous.append(k)
        else:
            unique[k] = n
    return unique, ambiguous


def _extract_attr_spec(scene: ocs_mod.Scene, node: ET.Element, what: str) -> Optional[dict[str, Any]]:
    """Build a structured Lua-applicable change spec for a leaf path like `pin1/pin2/@value` or `@transforms`."""
    if what.endswith("/#type"):
        return None
    parts = what.split("/")
    cur = node
    pin_chain: list[str] = []
    for seg in parts[:-1]:
        nxt = scene.pin_node(cur, seg)
        if nxt is None:
            return None
        pin_chain.append(seg)
        cur = nxt
    last = parts[-1]
    if last.startswith("@"):
        attr_name = last[1:]
        attr_el = ocs_mod.find_attr(cur, attr_name)
        if attr_el is None:
            return None
        attr_type = int(attr_el.get("type") or 0)
        if attr_el.get("animatorId") is not None:
            tr = scene.track(cur, attr_name)
            if tr is None or not tr.data:
                return None
            # For single-frame or static transforms/values, pass the first sample.
            if attr_name == "transforms":
                return {
                    "kind": "attr_matrices",
                    "pin_chain": pin_chain,
                    "attr": attr_name,
                    "attr_type": attr_type,
                    "matrices": [elem[0] for elem in tr.data],
                }
            return {
                "kind": "attr_value",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "values": tr.data[0][0],
            }
        raw_text = (attr_el.text or "").strip()
        if attr_name == "transforms":
            vals = ocs_mod.floats(raw_text)
            mats = [vals[i:i + 12] for i in range(0, len(vals) - (len(vals) % 12), 12)]
            return {
                "kind": "attr_matrices",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "matrices": mats,
            }
        if attr_type in (10, 11):  # AT_STRING, AT_FILENAME
            return {
                "kind": "attr_string",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "value": raw_text,
            }
        if attr_type == 1:  # AT_BOOL
            return {
                "kind": "attr_bool",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "value": raw_text not in ("0", "false", "False", ""),
            }
        if attr_type in (2, 3, 4, 5):  # AT_INT..AT_INT4
            nums = [int(round(v)) for v in ocs_mod.floats(raw_text)]
            return {
                "kind": "attr_int",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "values": nums,
            }
        if attr_type in (6, 7, 8, 9):  # AT_FLOAT..AT_FLOAT4
            nums = ocs_mod.floats(raw_text)
            return {
                "kind": "attr_float",
                "pin_chain": pin_chain,
                "attr": attr_name,
                "attr_type": attr_type,
                "values": nums,
            }
        return None
    # Pin connection change: `pin` -> target node
    pin_el = ocs_mod.find_pin(cur, last)
    if pin_el is None:
        return None
    conn = pin_el.get("connect")
    if conn is not None:
        target = scene.node(conn)
        if target is None:
            return None
        return {
            "kind": "connect",
            "pin_chain": pin_chain,
            "pin": last,
            "target_name": target.get("name") or "",
            "target_type": int(target.get("type") or 0),
        }
    return None


def plan_sync(
    base: ocs_mod.Scene,
    max_now: ocs_mod.Scene,
    octane_now: ocs_mod.Scene,
) -> dict[str, Any]:
    """Compute a 3-way sync plan between base (last sent), max_now, and octane_now.

    Returns:
      {
        "changes": [...],     # safe to apply (Octane still has base value)
        "conflicts": [...],   # both Max and Octane changed from base -> keep Octane
        "added": [...],       # new top-level nodes in Max (not in base or Octane)
        "removed": [...],     # top-level nodes in base & Octane that Max removed
        "skipped": [...],     # ambiguous or unmatched items (never guessed)
      }
    """
    kb, amb_b = _node_key_map(base)
    km, amb_m = _node_key_map(max_now)
    ko, amb_o = _node_key_map(octane_now)

    skipped: list[dict[str, Any]] = []
    ambiguous_all = set(amb_b) | set(amb_m) | set(amb_o)
    for name, ntype in sorted(ambiguous_all):
        skipped.append({
            "node": name,
            "type": ocs_mod.type_name(ntype),
            "pin": None,
            "reason": "ambiguous: multiple top-level nodes share this name and type",
        })

    # Added in Max (not in base, not already in Octane)
    added: list[dict[str, Any]] = []
    for k in sorted(km):
        if k in ambiguous_all:
            continue
        if k not in kb and k not in ko:
            added.append({
                "node": k[0],
                "type_id": int(k[1] or 0),
                "type": ocs_mod.type_name(k[1]),
            })

    # Removed in Max (was in base, missing from Max, still present in Octane)
    removed: list[dict[str, Any]] = []
    for k in sorted(kb):
        if k in ambiguous_all:
            continue
        if k not in km and k in ko:
            removed.append({
                "node": k[0],
                "type_id": int(k[1] or 0),
                "type": ocs_mod.type_name(k[1]),
            })

    # Changed pins/attributes on nodes present in base and max_now
    changes: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for k in sorted(set(kb) & set(km)):
        if k in ambiguous_all:
            continue
        if k not in ko:
            # Node was deleted in Octane by the user -> do not re-create unasked; report as skipped.
            fb_check: dict[str, tuple[str, Any]] = {}
            fm_check: dict[str, tuple[str, Any]] = {}
            ocs_mod._flatten(base, kb[k], "", fb_check)
            ocs_mod._flatten(max_now, km[k], "", fm_check)
            if any(not values_equal((fb_check.get(w) or (None, None))[1], (fm_check.get(w) or (None, None))[1])
                   for w in set(fb_check) | set(fm_check)):
                skipped.append({
                    "node": k[0],
                    "type": ocs_mod.type_name(k[1]),
                    "pin": None,
                    "reason": "node was deleted in Octane; skipped",
                })
            continue

        fb: dict[str, tuple[str, Any]] = {}
        fm: dict[str, tuple[str, Any]] = {}
        fo: dict[str, tuple[str, Any]] = {}
        ocs_mod._flatten(base, kb[k], "", fb)
        ocs_mod._flatten(max_now, km[k], "", fm)
        ocs_mod._flatten(octane_now, ko[k], "", fo)

        for what in sorted(set(fb) | set(fm)):
            # Skip internal metadata attributes that change noise-only on export
            if what.endswith("/#type") or what.endswith("@compatibilityVersion") or what.endswith("@position"):
                continue
            vb = fb.get(what)
            vm = fm.get(what)
            vo = fo.get(what)
            raw_b = vb[1] if vb else None
            raw_m = vm[1] if vm else None
            raw_o = vo[1] if vo else None

            # Did Max change this relative to base?
            if values_equal(raw_b, raw_m):
                continue
            # Does Octane already match Max?
            if values_equal(raw_o, raw_m):
                continue
            # Did Octane ALSO change this relative to base?
            if not values_equal(raw_o, raw_b):
                conflicts.append({
                    "node": k[0],
                    "type": ocs_mod.type_name(k[1]),
                    "pin": what,
                    "base": vb[0] if vb else "(absent)",
                    "max": vm[0] if vm else "(absent)",
                    "octane": vo[0] if vo else "(absent)",
                })
                continue

            spec = _extract_attr_spec(max_now, km[k], what)
            if spec is None:
                skipped.append({
                    "node": k[0],
                    "type": ocs_mod.type_name(k[1]),
                    "pin": what,
                    "reason": "change type cannot be applied directly via Lua",
                    "before": vb[0] if vb else "(absent)",
                    "after": vm[0] if vm else "(absent)",
                })
                continue

            changes.append({
                "node": k[0],
                "type_id": int(k[1] or 0),
                "type": ocs_mod.type_name(k[1]),
                "pin": what,
                "before": vb[0] if vb else "(absent)",
                "after": vm[0] if vm else "(absent)",
                "spec": spec,
            })

    return {
        "changes": changes,
        "conflicts": conflicts,
        "added": added,
        "removed": removed,
        "skipped": skipped,
    }


def _graft(new: ocs_mod.Scene, graph: ET.Element, node: ET.Element,
           replacing: Optional[ET.Element] = None) -> tuple[ET.Element, dict[str, str]]:
    """Put a copy of `node`, a top-level node of an old scene, into `graph` of `new`.

    Node ids are per file. The copy stands under the id of the node it replaces (what links to
    that one keeps working) and its other nodes take ids the new file does not use. Returns
    `(clone, renumbered)` so external pins can be rewired once every grafted node is in `graph`.
    """
    clone = copy.deepcopy(node)
    taken = {n.get("id") or "" for n in new.root.iter("node")} | {n.get("id") or "" for n in clone.iter("node")}
    spare = max((int(i) for i in taken if i.isdigit()), default=0)
    renumbered: dict[str, str] = {}
    for sub in clone.iter("node"):
        if sub is clone and replacing is not None and replacing.get("id"):
            fresh = replacing.get("id") or ""
        else:
            spare += 1
            fresh = str(spare)
        orig_id = sub.get("id")
        if orig_id:
            renumbered[orig_id] = fresh
        sub.set("id", fresh)
    if replacing is not None:
        index = list(graph).index(replacing)
        graph.remove(replacing)
        graph.insert(index, clone)
    else:
        graph.append(clone)
    new._by_id = None
    return clone, renumbered


def _rewire_grafted_pins(
    old: ocs_mod.Scene,
    tops: dict[tuple[str, str], ET.Element],
    clone: ET.Element,
    renumbered: dict[str, str],
) -> None:
    """Rewire internal and external `<pin connect='...'>` references on a grafted clone."""
    for pin in clone.iter("pin"):
        ref = pin.get("connect")
        if ref is None:
            continue
        if ref in renumbered:
            pin.set("connect", renumbered[ref])
            continue
        target = old.node(ref)
        match = tops.get((target.get("name") or "", target.get("type") or "")) if target is not None else None
        pin.set("connect", (match.get("id") or "-1") if match is not None else "-1")


def update_base_ocs(
    base_path: str,
    max_now_path: str,
    held_nodes: set[tuple[str, str]],
    kept_removed: Optional[set[tuple[str, str]]] = None,
    unadded: Optional[set[tuple[str, str]]] = None,
) -> None:
    """Advance base.ocs to max_now for what the sync carried into Octane, and no further.

    Nodes are (name, type name). The base is what the next sync measures Max's changes from, so
    whatever did not arrive has to stay different from Max in it:
      held_nodes: a conflict, or a change that was skipped or failed. The node keeps its old base.
      kept_removed: removed in Max but still in Octane (remove=False, or the removal failed). It
        stays in the base, so the removal is offered again.
      unadded: added in Max but not imported. It stays out of the base, so the add is offered again.
    Applied changes do not re-apply either way: the next sync finds Octane already at Max's value.
    """
    kept_removed = kept_removed or set()
    unadded = unadded or set()
    if not (held_nodes or kept_removed or unadded):
        import shutil
        shutil.copy2(max_now_path, base_path)
        return

    def named(element: ET.Element) -> tuple[str, str]:
        return (element.get("name") or "", ocs_mod.type_name(element.get("type")))

    old_base = ocs_mod.Scene(base_path)
    new_base = ocs_mod.Scene(max_now_path)
    kb, _ = _node_key_map(old_base)
    old_nodes = {named(element): element for element in kb.values()}
    ng = new_base.scene_graph()
    if ng is not None:
        grafted: list[tuple[ET.Element, dict[str, str]]] = []
        for child in list(ng.findall("node")):
            key = named(child)
            if key in unadded and key not in old_nodes:
                ng.remove(child)
                new_base._by_id = None
            elif key in held_nodes and key in old_nodes:
                grafted.append(_graft(new_base, ng, old_nodes[key], replacing=child))
        present = {named(child) for child in ng.findall("node")}
        for key in sorted(kept_removed):
            if key in old_nodes and key not in present:
                grafted.append(_graft(new_base, ng, old_nodes[key]))
        if grafted:
            tops = {(n.get("name") or "", n.get("type") or ""): n for n in ng.findall("node")}
            for clone, renumbered in grafted:
                _rewire_grafted_pins(old_base, tops, clone, renumbered)
    new_base.save(base_path)
