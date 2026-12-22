"""Search over everything a script can call: mx helpers, tools and the sdk.

Words are weighted by how rare they are, so "distance between two objects" is decided by
"distance", not by the forty tools that say "objects".
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

_WORD = re.compile(r"[a-z0-9]+")
_NOISE = frozenset(
    "a an and any are as at be between by can do for from get how i in into is it its me my of on one or "
    "some that the their them then this to two up use using want what when where which with".split())
# What people call a thing -> the words the manuals use for it.
_SYNONYMS = {
    "glb": "gltf", "duplicate": "clone", "copy": "clone", "screenshot": "capture", "picture": "capture",
    "photo": "capture", "snapshot": "capture", "uvs": "uv", "unwrapping": "unwrap", "texture": "map",
    "lamp": "light", "erase": "delete", "destroy": "delete", "subtract": "boolean", "cut": "boolean",
    "hole": "boolean", "union": "boolean", "intersect": "boolean", "floor": "surface", "ground": "surface",
    "sit": "drop", "snap": "align", "measure": "distance", "revolve": "lathe", "overlap": "contact",
    "overlapping": "contact", "collision": "contact", "penetrate": "contact", "tube": "sweep", "pipe": "sweep",
    "keyframe": "key", "animate": "animation", "bevel": "chamfer", "fbx": "import",
    "stop": "cancel", "interrupt": "cancel", "abort": "cancel",
}
# A name a script tries -> the one mx has, for "did you mean".
MEANS = {
    "screenshot": "capture", "snapshot": "capture", "duplicate": "clone", "copy": "clone", "instance": "clone",
    "place": "drop", "place_on": "drop", "snap": "align", "bounds": "bbox",
    "bounding_box": "bbox", "revolve": "lathe", "tube_along": "sweep", "remove": "delete", "erase": "delete",
    "empty": "dummy", "point": "dummy", "animate": "keyframes", "key": "keyframes",
    "uv": "uv_map", "uvw": "uv_map", "save": "manage_scene", "reset": "manage_scene", "overview": "scene",
    "collisions": "contacts", "overlaps": "contacts", "ray_cast": "raycast", "ray": "raycast", "difference": "boolean",
    "subtract": "boolean", "union": "boolean", "intersect": "boolean", "import_asset": "import_file",
    "objects": "find", "nodes": "find", "all": "find", "chamfer": "add_modifier", "bend": "add_modifier",
    "material_new": "material", "new_material": "material", "assign": "material",
}


def _stem(word: str) -> str:
    for ending in ("ing", "ies", "es", "ed", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)] + ("y" if ending == "ies" else "")
    return word


def words(text: str) -> list[str]:
    return [_stem(word) for word in _WORD.findall(text.lower()) if word not in _NOISE]


def _terms(query: str) -> dict[str, float]:
    """The query's words, and at a lower weight the word the manuals use instead."""
    terms: dict[str, float] = {}
    for raw in _WORD.findall(query.lower()):
        if raw in _NOISE:
            continue
        terms[_stem(raw)] = 1.0
        other = _SYNONYMS.get(raw) or _SYNONYMS.get(_stem(raw))
        if other:
            terms.setdefault(_stem(other), 0.8)
    return terms


def search(query: str, entries: Iterable[tuple[str, str, str, str]]) -> list[tuple[str, str]]:
    """(name, summary) of the entries that match, best first. An entry is (name, summary, text, kind)."""
    rows = []
    for name, summary, text, kind in entries:
        bare = name.split(".", 1)[1] if name.startswith("mx.") else name
        rows.append((name, summary, set(words(bare.replace("_", " ").replace(".", " "))), set(words(summary)),
                     set(words(text)), kind))
    seen: Counter[str] = Counter()
    for _, _, in_name, in_summary, in_text, _ in rows:
        seen.update(in_name | in_summary | in_text)
    terms = _terms(query)
    scored = []
    for name, summary, in_name, in_summary, in_text, kind in rows:
        score = 0.0
        for term, weight in terms.items():
            if term not in seen:
                continue
            rare = weight * math.log(1 + len(rows) / seen[term])
            if term in in_name:
                score += 3 * rare
            if term in in_summary:
                score += 2 * rare
            if term in in_text:
                score += rare
        if score:
            # A helper is the short way to the same thing.
            scored.append((-score * {"helper": 1.25, "tool": 1.0}.get(kind, 0.9), name, summary))
    return [(name, summary) for _, name, summary in sorted(scored)]
