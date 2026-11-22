"""Read, audit and diff Octane .ocs files (OCS2 XML).

Adapted from PowerOCS (powerocs/ocs.py, commit a712e81).
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any, Iterable, Optional

NT_GEO_MESH = 1
NT_GEO_GROUP = 3
NT_GEO_SCATTER = 5
NT_RENDERTARGET = 56
NT_OBJECTLAYER_MAP = 64
NT_OBJECTLAYER = 65
GT_STANDARD = 1          # the 'Scene' graph
ANIMATION_ONCE = 3       # octane.animationType.ONCE

# Floats per value for each attribute type (octane.attributeType).
WIDTH = {1: 1, 2: 1, 3: 2, 4: 3, 5: 4, 6: 1, 7: 2, 8: 3, 9: 4, 13: 12, 14: 1, 15: 2}

_TYPES: Optional[dict[str, dict[str, str]]] = None


def type_name(node_type: Any, kind: str = "nodeType") -> str:
    """NT_... name for a node type number, or the number as text if unknown."""
    global _TYPES
    if _TYPES is None:
        path = os.path.join(os.path.dirname(__file__), "data", "octane_types.json")
        with open(path, encoding="utf-8") as fh:
            _TYPES = json.load(fh)
    return _TYPES[kind].get(str(node_type), str(node_type))


def floats(text: Optional[str]) -> list[float]:
    return [float(v) for v in (text or "").split()]


def fmt(values: Iterable[float]) -> str:
    """Floats as .ocs text, with enough digits to round-trip a float32."""
    return " ".join("%.9g" % v for v in values)


def find_attr(node: ET.Element, name: str) -> Optional[ET.Element]:
    for a in node.findall("attr"):
        if a.get("name") == name:
            return a
    return None


def find_pin(node: ET.Element, name: str) -> Optional[ET.Element]:
    for p in node.findall("pin"):
        if p.get("name") == name:
            return p
    return None


def _unescape_xml(text: str) -> str:
    return (
        text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&apos;", "'")
        .replace("&amp;", "&")
    )


_FILENAME_ATTR_RE = re.compile(r"""<attr\s+name=["']filename["'][^>]*>([^<]+)</attr>""")


def scan_missing_files(ocs_path: str) -> list[str]:
    """Fast regex scan of an .ocs file for missing referenced asset paths.

    Runs before any Octane importFromFile call because importFromFile takes no
    missing-file callback and pops a blocking file picker per missing file,
    even under --no-gui.
    """
    path = os.path.abspath(ocs_path)
    base = os.path.dirname(path)
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    missing: list[str] = []
    seen: set[str] = set()
    for match in _FILENAME_ATTR_RE.finditer(text):
        raw = _unescape_xml(match.group(1)).strip()
        if not raw or raw in seen:
            continue
        seen.add(raw)
        full = raw if os.path.isabs(raw) else os.path.join(base, raw)
        if not os.path.exists(full):
            missing.append(raw)
    return missing


class Track:
    """The values of one attribute over time.

    times[t] is in seconds. data[e][t] is the value of element e at times[t],
    as a list of floats; a plain attribute has one element.
    """

    def __init__(self, times: list[float], data: list[list[list[float]]], animated: bool) -> None:
        self.times = times
        self.data = data
        self.animated = animated

    @property
    def elements(self) -> int:
        return len(self.data)


class Scene:
    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        self.tree = ET.parse(path)
        self.root = self.tree.getroot()
        self.version = self.root.get("version")
        self._by_id: Optional[dict[str, ET.Element]] = None
        self._next_id: Optional[int] = None

    @classmethod
    def from_string(cls, xml_text: str, path: str = "<memory>") -> "Scene":
        """Construct a Scene from an OCS2 XML string."""
        obj = cls.__new__(cls)
        obj.path = path
        obj.root = ET.fromstring(xml_text)
        obj.tree = ET.ElementTree(obj.root)
        obj.version = obj.root.get("version")
        obj._by_id = None
        obj._next_id = None
        return obj

    # ---- navigation ---------------------------------------------------------

    def node(self, node_id: Optional[str]) -> Optional[ET.Element]:
        if node_id is None:
            return None
        if self._by_id is None:
            self._by_id = {n.get("id") or "": n for n in self.root.iter("node")}
        return self._by_id.get(node_id)

    def all_nodes(self) -> list[ET.Element]:
        return list(self.root.iter("node"))

    def scene_graph(self) -> Optional[ET.Element]:
        """The graph that holds the scene. A Studio save also has a settings graph."""
        graphs = self.root.findall("graph")
        for g in graphs:
            if g.get("name") == "Scene":
                return g
        for g in graphs:
            if g.get("type") == str(GT_STANDARD):
                return g
        return graphs[0] if graphs else None

    def top_nodes(self, node_type: Optional[int] = None) -> list[ET.Element]:
        g = self.scene_graph()
        nodes = g.findall("node") if g is not None else []
        if node_type is None:
            return nodes
        return [n for n in nodes if n.get("type") == str(node_type)]

    def find(self, name: str, node_type: Optional[int] = None) -> list[ET.Element]:
        """Top-level nodes of the scene graph with this name."""
        return [n for n in self.top_nodes(node_type) if n.get("name") == name]

    def pin_node(self, node: ET.Element, pin_name: str) -> Optional[ET.Element]:
        """The node a pin leads to: the linked node, or the node the pin owns."""
        p = find_pin(node, pin_name)
        if p is None:
            return None
        if p.get("connect") is not None:
            return self.node(p.get("connect"))
        return p.find("node")

    def render_target(self) -> Optional[ET.Element]:
        """The render target that has geometry or a camera linked."""
        targets = self.top_nodes(NT_RENDERTARGET)
        for rt in targets:
            for name in ("mesh", "camera"):
                p = find_pin(rt, name)
                if p is not None and p.get("connect") is not None:
                    return rt
        return targets[0] if targets else None

    def camera(self) -> Optional[ET.Element]:
        rt = self.render_target()
        return self.pin_node(rt, "camera") if rt is not None else None

    def scatters(self) -> list[ET.Element]:
        return self.top_nodes(NT_GEO_SCATTER)

    def static_objects(self) -> list[str]:
        """Names of the objects the bridge merged into one mesh instead of giving each a scatter."""
        rt = self.render_target()
        geo = self.pin_node(rt, "mesh") if rt is not None else None
        names: list[str] = []
        if geo is None:
            return names
        for pin in geo.findall("pin"):
            target = self.pin_node(geo, pin.get("name") or "")
            if target is None or target.get("type") != str(NT_OBJECTLAYER_MAP):
                continue
            for layer_pin in target.findall("pin"):
                layer = self.pin_node(target, layer_pin.get("name") or "")
                if layer is None or layer.get("type") != str(NT_OBJECTLAYER):
                    continue
                name = layer.get("name") or ""
                found = re.match("ol-(.*)-[0-9]+$", name)
                names.append(found.group(1) if found else name)
        return names

    # ---- attribute values ---------------------------------------------------

    def track(self, node: ET.Element, attr_name: str) -> Optional[Track]:
        """Read an attribute, animated or not. None if the node lacks it."""
        a = find_attr(node, attr_name)
        if a is None:
            return None
        width = WIDTH.get(int(a.get("type") or 0), 1)
        anim_id = a.get("animatorId")
        if anim_id is None:
            vals = floats(a.text)
            count = len(vals) // width
            return Track([0.0], [[vals[e * width:(e + 1) * width]] for e in range(count)], False)
        anim = next(x for x in node.findall("anim") if x.get("id") == anim_id)
        vals = floats(anim.text)
        pattern = floats(anim.get("pattern")) or [0.0]
        period = float(anim.get("period") or 0.0)
        if anim.get("numtimes") is not None:
            n_times = int(anim.get("numtimes") or 0)
            n_elem = len(vals) // (width * n_times) if n_times else 0
        else:
            n_times = len(vals) // width
            n_elem = 1
        n = len(pattern)
        times = [pattern[i % n] + (i // n) * period for i in range(n_times)]
        data = [
            [vals[(e * n_times + t) * width:(e * n_times + t + 1) * width] for t in range(n_times)]
            for e in range(n_elem)
        ]
        return Track(times, data, True)

    def _new_data_id(self) -> int:
        """Animators and arrays share one id space."""
        if self._next_id is None:
            used = [0]
            for el in self.root.iter("anim"):
                used.append(int(el.get("id") or 0))
            for el in self.root.iter("attr"):
                for key in ("animatorId", "arrayId"):
                    val = el.get(key)
                    if val is not None:
                        used.append(int(val))
            self._next_id = max(used) + 1
        self._next_id += 1
        return self._next_id - 1

    def set_track(
        self,
        node: ET.Element,
        attr_name: str,
        times: list[float],
        data: list[list[list[float]]],
        array: bool = False,
    ) -> None:
        """Animate an attribute. data[e][t] is a list of floats, as in Track."""
        a = find_attr(node, attr_name)
        if a is None:
            raise KeyError(f"node {node.get('name')!r} has no attribute {attr_name!r}")
        n_times = len(times)
        if any(len(element) != n_times for element in data):
            raise ValueError("every element needs one value per time")
        anim_id = a.get("animatorId")
        anim = None
        if anim_id is not None:
            anim = next((x for x in node.findall("anim") if x.get("id") == anim_id), None)
        if anim is None:
            anim = ET.Element("anim")
            anim.tail = a.tail
            node.insert(list(node).index(a), anim)
            anim_id = str(self._new_data_id())
        for key in list(anim.attrib):
            del anim.attrib[key]
        last = times[-1]
        anim.set("id", anim_id)
        anim.set("type", "regular")
        anim.set("dataType", a.get("type") or "")
        if array:
            anim.set("period", fmt([last - times[0] + 1.0]))
            anim.set("animationType", str(ANIMATION_ONCE))
            anim.set("endTime", fmt([last]))
            anim.set("numtimes", str(n_times))
            anim.set("pattern", fmt(times))
        else:
            if len(data) != 1:
                raise ValueError("a plain attribute has one element")
            step = times[1] - times[0] if n_times > 1 else 0.0
            even = all(abs(times[i] - i * step) <= 1e-6 * max(1.0, abs(last)) for i in range(n_times))
            if n_times < 2 or not even:
                raise ValueError("a plain attribute needs at least two evenly spaced times starting at 0")
            anim.set("period", fmt([step]))
            anim.set("animationType", str(ANIMATION_ONCE))
            anim.set("endTime", fmt([last]))
            anim.set("pattern", "0")
        anim.text = fmt(v for element in data for value in element for v in value)
        a.set("animatorId", anim_id)
        a.attrib.pop("arrayId", None)
        a.text = ""

    def save(self, path: str) -> None:
        self.tree.write(path, encoding="utf-8", xml_declaration=True)


# ---- audit ------------------------------------------------------------------

def audit(path: str) -> dict[str, Any]:
    """Summarize an .ocs and list what is wrong with it. Returns a dict."""
    scene = Scene(path)
    base = os.path.dirname(scene.path)
    nodes = scene.all_nodes()
    top = scene.top_nodes()
    out: dict[str, Any] = {
        "file": scene.path,
        "bytes": os.path.getsize(scene.path),
        "version": scene.version,
        "nodes": len(nodes),
        "top_level": len(top),
        "problems": [],
        "warnings": [],
    }
    out["top_level_types"] = dict(Counter(type_name(n.get("type")) for n in top).most_common())

    rt = scene.render_target()
    out["render_target"] = None
    group_inputs = group_connected = 0
    if rt is None:
        out["problems"].append("no render target")
    else:
        cam = scene.camera()
        film = scene.pin_node(rt, "filmSettings")
        res = scene.pin_node(film, "resolution") if film is not None else None
        res_track = scene.track(res, "value") if res is not None else None
        out["render_target"] = {
            "name": rt.get("name"),
            "camera": None if cam is None else f"{cam.get('name')} [{type_name(cam.get('type'))}]",
            "resolution": [int(v) for v in res_track.data[0][0][:2]] if res_track and res_track.data else None,
        }
        if cam is None:
            out["problems"].append("the render target has no camera")
        geo = scene.pin_node(rt, "mesh")
        if geo is not None and geo.get("type") == str(NT_GEO_GROUP):
            pins = geo.findall("pin")
            group_inputs = len(pins)
            group_connected = sum(1 for p in pins if p.get("connect") is not None or p.find("node") is not None)
        elif geo is not None:
            group_inputs = group_connected = 1

    scatters = scene.scatters()
    instances = coincident = 0
    for sc in scatters:
        tr = scene.track(sc, "transforms")
        if tr is None:
            continue
        instances += tr.elements
        placed: set[tuple[float, ...]] = set()
        for element in tr.data:
            key = tuple(round(v, 5) for v in element[0])
            coincident += int(key in placed)
            placed.add(key)
    out["geometry"] = {
        "group_inputs": group_inputs,
        "group_connected": group_connected,
        "meshes": len(scene.top_nodes(NT_GEO_MESH)),
        "scatters": len(scatters),
        "instances": instances,
        "coincident_instances": coincident,
        "static_objects": len(scene.static_objects()),
        "lights": sum(1 for n in top if type_name(n.get("type")).startswith("NT_LIGHT_")),
    }
    if coincident:
        out["warnings"].append(
            f"{coincident} instance(s) sit exactly on another instance of the same mesh "
            "(the same object visible more than once in Max)"
        )
    if group_connected == 0:
        out["problems"].append(
            "no geometry: Octane was not holding the scene when this was exported "
            "(the Octane viewport has to be rendering)"
        )

    linked = {p.get("connect") for n in nodes for p in n.findall("pin") if p.get("connect") is not None}
    top_ids = {n.get("id") for n in top}
    by_ext: Counter = Counter()
    missing: list[str] = []
    empty: Counter = Counter()
    unused: Counter = Counter()
    for n in nodes:
        a = find_attr(n, "filename")
        if a is None or n.get("type") == str(NT_GEO_SCATTER):
            continue
        text = (a.text or "").strip()
        if not text:
            in_use = n.get("id") in linked or n.get("id") not in top_ids
            (empty if in_use else unused)[type_name(n.get("type"))] += 1
            continue
        by_ext[os.path.splitext(text)[1].lower() or "(none)"] += 1
        full = text if os.path.isabs(text) else os.path.join(base, text)
        if not os.path.exists(full):
            missing.append(text)
    out["files"] = {
        "by_extension": dict(by_ext),
        "missing": missing,
        "empty_filename": dict(empty),
        "empty_filename_unused": dict(unused),
    }
    if missing:
        out["problems"].append(f"{len(missing)} referenced file(s) not found")

    animators = multi = 0
    end = 0.0
    for n in nodes:
        for a in n.findall("attr"):
            if a.get("animatorId") is None:
                continue
            animators += 1
            tr = scene.track(n, a.get("name") or "")
            if tr and len(tr.times) > 2:
                multi += 1
            if tr and tr.times:
                end = max(end, tr.times[-1])
    out["animation"] = {"animators": animators, "more_than_two_samples": multi, "last_time": end}
    out["ok"] = not out["problems"]
    return out


def format_audit(a: dict[str, Any]) -> str:
    g, f, an, rt = a["geometry"], a["files"], a["animation"], a["render_target"]
    lines = [
        f"{a['file']}",
        f"  OCS2 {a['version']}, {a['bytes'] / 1048576:.2f} MB, {a['nodes']} nodes ({a['top_level']} top-level)",
    ]
    if rt:
        res = "x".join(str(v) for v in rt["resolution"]) if rt["resolution"] else "?"
        lines.append(f"  render target: {rt['name']}, {res}, camera: {rt['camera']}")
    lines.append(
        f"  geometry: {g['group_connected']} of {g['group_inputs']} group inputs connected, "
        f"{g['meshes']} meshes, {g['scatters']} scatters, {g['instances']} instances"
    )
    if g.get("static_objects") or g.get("lights"):
        lines.append(
            f"  {g.get('static_objects', 0)} object(s) merged into one static mesh, "
            f"{g.get('lights', 0)} light node(s)"
        )
    exts = ", ".join(f"{n} {e}" for e, n in sorted(f["by_extension"].items())) or "none"
    lines.append(f"  files: {exts}; {len(f['missing'])} missing")
    for m in f["missing"][:10]:
        lines.append(f"    missing: {m}")
    if f["empty_filename"] or f["empty_filename_unused"]:
        used = ", ".join(f"{n} {t}" for t, n in sorted(f["empty_filename"].items())) or "none"
        lines.append(
            f"  nodes with an empty filename: in use: {used}; "
            f"linked to nothing: {sum(f['empty_filename_unused'].values())}"
        )
    lines.append(
        f"  animation: {an['animators']} animators, {an['more_than_two_samples']} with more than "
        f"two samples, last sample at {an['last_time']:.4f} s"
    )
    for w in a["warnings"]:
        lines.append(f"  WARNING: {w}")
    for p in a["problems"]:
        lines.append(f"  PROBLEM: {p}")
    if a["ok"]:
        lines.append("  no problems found")
    return "\n".join(lines)


# ---- diff -------------------------------------------------------------------

def _flatten(scene: Scene, node: ET.Element, prefix: str, out: dict[str, tuple[str, Any]]) -> None:
    for a in node.findall("attr"):
        key = f"{prefix}@{a.get('name')}"
        if a.get("animatorId") is not None:
            anim = next((x for x in node.findall("anim") if x.get("id") == a.get("animatorId")), None)
            tr = scene.track(node, a.get("name") or "")
            n_times = len(tr.times) if tr else 0
            n_elems = tr.elements if tr else 0
            last_t = tr.times[-1] if (tr and tr.times) else 0.0
            shown = f"<{n_times} samples x {n_elems} element(s), ends {last_t:.4f} s>"
            out[key] = (shown, (anim.text or "").split() if anim is not None else [])
        else:
            text = " ".join((a.text or "").split())
            out[key] = (text if len(text) <= 80 else text[:77] + "...", text)
    for p in node.findall("pin"):
        key = f"{prefix}{p.get('name')}"
        if p.get("connect") is not None:
            target = scene.node(p.get("connect"))
            label = "?" if target is None else f"{target.get('name')} [{type_name(target.get('type'))}]"
            out[key] = (f"-> {label}", f"-> {label}")
        else:
            sub = p.find("node")
            if sub is None:
                out[key] = ("(empty)", "")
            else:
                out[key + "/#type"] = (type_name(sub.get("type")), sub.get("type"))
                _flatten(scene, sub, key + "/", out)


def _keyed(scene: Scene) -> dict[tuple[str, Optional[str], int], ET.Element]:
    """Top-level nodes keyed by (name, type, occurrence)."""
    seen: Counter = Counter()
    keyed: dict[tuple[str, Optional[str], int], ET.Element] = {}
    for n in scene.top_nodes():
        k = (n.get("name") or "", n.get("type"))
        keyed[(k[0], k[1], seen[k])] = n
        seen[k] += 1
    return keyed


def diff_scenes(a: Scene, b: Scene) -> dict[str, Any]:
    """Compare the scene graphs of two Scene objects, node by node."""
    ka, kb = _keyed(a), _keyed(b)

    def label(key: tuple[str, Optional[str], int]) -> str:
        return f"{key[0]} [{type_name(key[1])}]" + (f" #{key[2] + 1}" if key[2] else "")

    result: dict[str, Any] = {
        "added": [label(k) for k in kb if k not in ka],
        "removed": [label(k) for k in ka if k not in kb],
        "changed": [],
    }
    for k in ka:
        if k not in kb:
            continue
        fa: dict[str, tuple[str, Any]] = {}
        fb: dict[str, tuple[str, Any]] = {}
        _flatten(a, ka[k], "", fa)
        _flatten(b, kb[k], "", fb)
        for what in sorted(set(fa) | set(fb)):
            va, vb = fa.get(what), fb.get(what)
            if va is None or vb is None or va[1] != vb[1]:
                result["changed"].append(
                    (label(k), what, va[0] if va else "(absent)", vb[0] if vb else "(absent)")
                )
    return result


def diff(path_a: str, path_b: str) -> dict[str, Any]:
    """Compare the scene graphs of two .ocs files, node by node.

    Top-level nodes are paired by name and type. Returns
    {"added": [...], "removed": [...], "changed": [(node, what, before, after)]}.
    """
    return diff_scenes(Scene(path_a), Scene(path_b))


def format_diff(d: dict[str, Any], limit: int = 60) -> str:
    lines = [f"{len(d['added'])} added, {len(d['removed'])} removed, {len(d['changed'])} changed value(s)"]
    for tag in ("added", "removed"):
        for name in d[tag][:limit]:
            lines.append(f"  {tag}: {name}")
        if len(d[tag]) > limit:
            lines.append(f"  ... and {len(d[tag]) - limit} more {tag}")
    for node, what, before, after in d["changed"][:limit]:
        lines.append(f"  {node}  {what}: {before}  ->  {after}")
    if len(d["changed"]) > limit:
        lines.append(f"  ... and {len(d['changed']) - limit} more changed")
    return "\n".join(lines)
