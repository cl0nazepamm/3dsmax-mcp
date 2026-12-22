"""What lets a call be written the way it reads: nodes, tuples and everyday argument names.

Every tool names its arguments its own way (name, target, target_name, names, ...). adapt()
fits a call to the tool's signature before it is validated, so one place serves them all:

    mx.inspect_object(node)                    -> handle=<the node's handle>
    mx.transform_object(node=lamp, rot=r)      -> handle=..., rotate=[...]
    mx.delete_objects([a, b])                  -> handles=[...]

A name is mapped only when the tool does not take it, exactly one argument of the same meaning
is in the signature, and the call does not give that one too. Anything else is left for the
validation, which answers with the signature.
"""

from __future__ import annotations

import functools
import inspect
import os
import sys
from collections.abc import Mapping, Sequence
from itertools import chain
from typing import Any, Iterable

# Arguments that mean the same thing, the first that a tool takes wins.
_ONE_NODE = ("name", "target", "object_name", "target_name", "target_object", "node", "object", "obj", "node_name")
_MANY_NODES = ("names", "targets", "objects", "nodes", "node_names", "assign_to", "children")
_SAME: tuple[tuple[str, ...], ...] = (
    _ONE_NODE,
    _MANY_NODES,
    ("pos", "position", "location"),
    ("rotate", "rot", "rotation"),
    ("params", "properties", "parameters", "props", "settings"),
    ("property", "property_name", "prop", "param", "parameter", "attribute"),
    ("value", "property_value"),
    ("modifier", "modifier_class", "modifier_name", "class_name", "cls", "type"),
    ("class_name", "cls", "type", "class_"),
    ("material_class", "class_name", "cls", "type"),
    ("material_name", "name"),
    ("path", "file_path", "filepath", "filename", "file", "folder", "directory"),
    ("folder", "path", "directory", "dir"),
    ("file_path", "path", "filepath", "filename", "file"),
    ("operations", "ops", "edits"),
    ("edits", "ops", "operations"),
    ("code", "script", "source_code"),
    ("query", "search", "text"),
    ("pattern", "name_pattern", "glob"),
    ("limit", "max_results", "max_items"),
    ("frames", "frame_range"),
)


def own(value: Any) -> Any:
    """A pymxs node as the sdk's node, its points, angles and colors as tuples, its arrays as lists; anything else as
    it is. A pymxs node's .handle is another number, and walking over a pymxs material or modifier never ends."""
    if type(value).__name__ != "MXSWrapperBase" or "_mx" not in sys.modules:
        return value
    try:
        return sys.modules["_mx"].nodes[value]
    except Exception:  # noqa: BLE001 - a pymxs number, point, material: no node
        pass
    try:
        kind = str(sys.modules["pymxs"].runtime.classOf(value))
        if kind in ("Point3", "EulerAngles"):
            return (float(value.x), float(value.y), float(value.z))
        if kind == "Color":
            return (float(value.r) / 255, float(value.g) / 255, float(value.b) / 255)
        if kind == "Array":
            return [own(value[k]) for k in range(len(value))]
    except Exception:  # noqa: BLE001 - whatever it is, the call it was given to says what it takes
        pass
    return value


_LISTS = frozenset({list, tuple})
# Arguments that are numbers whatever the helper: a pymxs object in one of them is a mistake.
_COORDINATES = frozenset({"pos", "position", "location", "rot", "rotation", "scale", "size", "offset", "center", "origin",
                          "direction"})


def _taken(name: str, value: Any) -> Any:
    if type(value) in _LISTS:
        return type(value)(map(own, value)) if value and type(value[0]).__name__ == "MXSWrapperBase" else value
    value = own(value)
    if name in _COORDINATES and type(value).__name__ == "MXSWrapperBase":
        raise TypeError(f"{name} takes numbers, not {value!r}")
    return value


@functools.lru_cache(maxsize=None)
def taking(helper: Any) -> Any:
    """An mx helper that takes pymxs values as it does its own (see own)."""
    order = list(inspect.signature(helper).parameters)

    @functools.wraps(helper)
    def call(*args: Any, **given: Any) -> Any:
        return helper(*(_taken(order[k] if k < len(order) else "", value) for k, value in enumerate(args)),
                      **{key: _taken(key, value) for key, value in given.items()})

    return call


def is_node(value: Any) -> bool:
    """An sdk, pymxs or mx.Node node: something with a handle and a name that is not a class or a string."""
    value = own(value)
    return (not isinstance(value, (str, bytes, type, dict)) and hasattr(value, "handle")
            and isinstance(getattr(value, "name", None), str)
            and hasattr(type(value), "bbox"))  # asked of the class: the property reads the scene


def flat(targets: Iterable[Any]) -> list[Any]:
    """Nodes and names out of a call's *targets, lists of them opened: f(a, b) and f([a, b]) alike."""
    out: list[Any] = []
    for target in targets:
        target = own(target)
        if target is None:
            continue
        if isinstance(target, (list, tuple, set, frozenset)) or (
                not isinstance(target, str) and not is_node(target) and hasattr(target, "__iter__")):
            out += flat(target)
        else:
            out.append(target)
    return out


_NUMBERS = frozenset({int, float})


def plain(value: Any) -> Any:
    """Tuples and Point3 as lists, paths as text, nodes as their names, however deep."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if type(value) in _LISTS:  # numbers in lists come by the hundred thousand
        if _NUMBERS.issuperset(map(type, value)):
            return list(value)
        if _LISTS.issuperset(map(type, value)) and _NUMBERS.issuperset(map(type, chain.from_iterable(value))):
            return list(map(list, value))
        return [plain(item) for item in value]
    if is_node(value):
        return own(value).name
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain(item) for item in value]
    mine = own(value)
    return value if mine is value else plain(mine)


def _handles(nodes: Sequence[Any]) -> list[int] | None:
    found = [getattr(node, "handle", None) for node in nodes]
    return [int(handle) for handle in found] if found and all(found) else None


def _fits(name: str, takes: Mapping[str, Any], given: Mapping[str, Any]) -> str | None:
    """The one argument the tool takes that means what `name` does, or None."""
    for group in _SAME:
        if name not in group:
            continue
        for other in group:
            if other != name and other in takes and other not in given:
                return other
    return None


def adapt(signature: inspect.Signature | None, args: Sequence[Any], given: Mapping[str, Any]) -> dict[str, Any]:
    """The call's arguments under the names the tool takes, as plain values."""
    call = {key: value for key, value in given.items() if value is not None}
    if signature is None:
        if args:
            raise TypeError("pass this tool's arguments by name")
        return {key: plain(value) for key, value in call.items()}
    takes = signature.parameters
    order = list(takes)
    if len(args) > len(order):
        raise TypeError(f"takes {len(order)} arguments ({', '.join(order)}), {len(args)} were given")
    for key, value in zip(order, args):
        if key in call:
            raise TypeError(f"got {key!r} twice")
        if value is not None:
            call[key] = value

    for key in [key for key in call if key not in takes]:
        fit = _fits(key, takes, call)
        if fit is None and key in _MANY_NODES:  # nodes=[lamp] for a tool that takes one
            items = flat([call[key]])
            fit = next((one for one in _ONE_NODE if one in takes and one not in call), None) if len(items) == 1 else None
            if fit:
                call[fit] = items[0]
                del call[key]
                continue
        if fit is None and key in _ONE_NODE:  # node=lamp for a tool that takes several
            fit = next((many for many in _MANY_NODES if many in takes and many not in call), None)
        if fit:
            call[fit] = call.pop(key)

    out: dict[str, Any] = {}
    for key, value in call.items():
        value = own(value)
        if is_node(value):
            if key == "name" and "handle" in takes and "handle" not in call and value.handle:
                out["handle"] = int(value.handle)
                continue
            out[key] = [value.name] if key in _MANY_NODES else value.name
            if key in _MANY_NODES and key == "names" and "handles" in takes and "handles" not in call and value.handle:
                del out[key]
                out["handles"] = [int(value.handle)]
            continue
        if key in _MANY_NODES and isinstance(value, (list, tuple, set, frozenset)):
            nodes = flat([value])
            if nodes and all(is_node(node) for node in nodes):
                handles = _handles(nodes)
                if key == "names" and "handles" in takes and "handles" not in call and handles:
                    out["handles"] = handles
                    continue
        out[key] = plain(value)
    return out


class Result(dict):
    """A tool's reply: a dict whose keys also read as attributes, report.pairs[0].status.

    A key it does not have is answered with the ones it has.
    """

    __slots__ = ()

    def _lacks(self, key: Any) -> str:
        return f"no {key!r} in this result; it has: {', '.join(map(str, self.keys())) or 'nothing'}"

    def __missing__(self, key: Any) -> Any:
        raise KeyError(self._lacks(key))

    def __getattr__(self, name: str) -> Any:
        if name in self:
            return self[name]
        raise AttributeError(self._lacks(name))


def result(value: Any) -> Any:
    """A tool's result with every dict in it a Result."""
    if isinstance(value, Result):
        return value
    if isinstance(value, dict):
        return Result((key, result(item)) for key, item in value.items())
    if isinstance(value, list):
        return [result(item) for item in value]
    return value


def holds_object(value: Any) -> bool:
    """Whether a map itself, the sdk's or a pymxs one, is in a parameter value."""
    if isinstance(value, dict):
        return any(map(holds_object, value.values()))
    return not (value is None or isinstance(value, (bool, int, float, str, list, tuple, os.PathLike)))
