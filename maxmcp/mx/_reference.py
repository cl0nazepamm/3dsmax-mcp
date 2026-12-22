"""The sdk (_mx) reference, read from the module itself: mx.help("sdk...") and the generated docs.

Agents and people read the same text: mx.help("sdk") inside a script, and
docs/mx-sdk-reference.md, which scripts/codegen/gen_mx_reference.py writes from a running Max.
The same walk checks the module against the API conventions (lint, check); the
generator writes nothing while check() reports a problem.

_mx exists only inside 3ds Max. For the MCP server the generator also writes what documents
it as data (dump, maxmcp/assets/sdk_reference.json); carried() makes a module of that data
which reads like _mx here, so a page or an error is the same text in both.
"""

from __future__ import annotations

import difflib
import inspect
import json
import re
from functools import lru_cache
from types import ModuleType
from typing import Any

from ..assets import ASSETS

DATA = ASSETS / "sdk_reference.json"

_SIGNATURE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\(.*\)( -> .+)?$")
_UNION = re.compile(r"typing\.(Optional|Union)\[")


def _unions(text: str) -> str:
    """`X | None` and `A | B` where the nanobind of 3ds Max 2023 writes typing.Optional[X] and typing.Union[A, B]."""
    found = _UNION.search(text)
    while found:
        types, depth, begin, end = [], 0, found.end(), found.end()
        while end < len(text) and (depth or text[end] != "]"):
            depth += {"[": 1, "]": -1}.get(text[end], 0)
            if text[end] == "," and not depth:
                types.append(text[begin:end].strip())
                begin = end + 1
            end += 1
        types.append(text[begin:end].strip())
        if found.group(1) == "Optional":
            types.append("None")
        text = text[:found.start()] + " | ".join(types) + text[end + 1:]
        found = _UNION.search(text)
    return text


def _split(doc: str | None) -> tuple[list[str], str]:
    """(signature lines, text) of a nanobind docstring: signatures first, then a blank line."""
    lines = _unions(doc or "").strip().splitlines()
    signatures: list[str] = []
    while lines and _SIGNATURE.match(lines[0].strip()):
        signatures.append(lines.pop(0).strip())
    return signatures, "\n".join(lines).strip()


def _public(names: list[str]) -> list[str]:
    return [name for name in names if not name.startswith("_")]


# What every collection answers (native/mx/mx_collection.h): [key], get(key), `in`, len(),
# iteration, and a call that lists by wildcard and the collection's own filters. new and
# remove exist where the collection can create and delete.
COLLECTION_MEMBERS = ("__getitem__", "get", "__contains__", "__iter__", "__len__", "__call__")


def _is_collection(module: Any, value: Any) -> bool:
    """An object of one of the module's own classes that sits in the module: nodes, layers, ..."""
    return (not inspect.isclass(value) and not inspect.isroutine(value)
            and getattr(type(value), "__module__", None) == getattr(module, "__name__", "")
            and hasattr(type(value), "__getitem__"))


def _kind(value: Any, module: Any = None) -> str:
    if inspect.isclass(value):
        return "exception" if issubclass(value, BaseException) else "class"
    if isinstance(value, property):
        return "property"
    if module is not None and _is_collection(module, value):
        return "collection"
    if callable(value):
        return "function"
    return "value"


def _collection_classes(module: Any) -> set[type]:
    return {type(getattr(module, name)) for name in _public(sorted(dir(module)))
            if _is_collection(module, getattr(module, name))}


def _summary(text: str) -> str:
    first = text.strip().split("\n\n")[0].replace("\n", " ")
    return first if len(first) <= 160 else first[:157].rstrip() + "..."


_GETTER = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*)?\(self\) -> (.+)$")


def _property_type(cls: type, name: str, prop: property) -> str:
    for text in (getattr(getattr(cls, f"_get_{name}", None), "__doc__", None),
                 getattr(prop.fget, "__doc__", None), prop.__doc__):
        first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
        match = _GETTER.match(first)
        if match:
            return _unions(match.group(1))
    return ""


def _property_doc(prop: property) -> str:
    """The property's description; a bare getter signature is not one."""
    text = (prop.__doc__ or "").strip()
    return "" if _GETTER.match(text.splitlines()[0] if text else "") else text


def _property_line(cls: type, name: str, prop: property) -> str:
    details = [part for part in (_property_type(cls, name, prop), "settable" if prop.fset is not None else "")
               if part]
    doc = _summary(_property_doc(prop))
    return f"- `.{name}`" + (f" ({', '.join(details)})" if details else "") + (f": {doc}" if doc else "")


_CALL = re.compile(r"^__call__\(self(, )?")
_ITEM = re.compile(r"^__getitem__\(self, (.*)\)( -> .+)$")


def _collection_lines(name: str, cls: type) -> list[str]:
    """A collection's members: its call and [key] first, then what _member_lines gives."""
    lines: list[str] = []
    signatures, text = _split(getattr(vars(cls).get("__call__"), "__doc__", None))
    if signatures:
        lines.append(f"- `{name}{_CALL.sub('(', signatures[0])}`: {_summary(text)}")
    signatures, _ = _split(getattr(vars(cls).get("__getitem__"), "__doc__", None))
    if signatures:
        key = _ITEM.sub(lambda match: f"[{match.group(1)}]{match.group(2)}", signatures[0])
        lines.append(f"- `{name}{key}`: The item of that key; NotFound or Ambiguous otherwise. "
                     f"`key in {name}`, `len({name})` and `for item in {name}` work as on a list.")
    return lines + _member_lines(cls)


def _member_lines(cls: type) -> list[str]:
    lines: list[str] = []
    for name in _public(sorted(vars(cls))):
        value = vars(cls)[name]
        if isinstance(value, property):
            lines.append(_property_line(cls, name, value))
        elif callable(value) and not inspect.isclass(value):
            signatures, text = _split(getattr(value, "__doc__", None))
            shown = re.sub(r"\(self(, )?", "(", signatures[0]) if signatures else f"{name}(...)"
            lines.append(f"- `.{shown}`: {_summary(text)}")
        elif not inspect.isclass(value):
            lines.append(f"- `.{name}` = {value!r}")
    return lines


def _function_block(name: str, fn: Any) -> list[str]:
    signatures, text = _split(getattr(fn, "__doc__", None))
    out = [f"### `{signatures[0] if signatures else name + '(...)'}`"]
    out += [f"`{extra}`  " for extra in signatures[1:]]
    out += ["", text or "(no description)", ""]
    return out


def catalog(module: Any) -> list[tuple[str, str, str, str]]:
    """(name, summary, text, "sdk") of the module's functions and collections, for mx.find_tools."""
    entries = []
    for name in _public(sorted(dir(module))):
        value = getattr(module, name)
        kind = _kind(value, module)
        if kind == "function":
            _, text = _split(value.__doc__)
        elif kind == "collection":
            text = (type(value).__doc__ or "").strip()
        else:
            continue
        entries.append((f"sdk.{name}", _summary(text) if text else "", text, "sdk"))
    return entries


def reference(module: Any, title: str = "sdk") -> str:
    """The whole module as Markdown: functions, classes with their members, errors, values."""
    names = _public(sorted(dir(module)))
    groups: dict[str, list[str]] = {"collection": [], "function": [], "class": [], "exception": [], "value": []}
    for name in names:
        groups[_kind(getattr(module, name), module)].append(name)
    hidden = _collection_classes(module)
    out = [f"# {title} reference", "", (module.__doc__ or "").strip(), "",
           f"Build `{getattr(module, 'BUILD', '?')}`, 3ds Max SDK {getattr(module, 'MAX_VERSION', '?')}.", ""]
    out += ["## Collections", "",
            "What the scene or 3ds Max has many of. Every collection answers the same way: `c[key]`, "
            "`c.get(key)`, `key in c`, `len(c)`, iteration, and `c(pattern, ...)` to list by wildcard.", ""]
    for name in groups["collection"]:
        cls = type(getattr(module, name))
        out += [f"### {name}", "", (cls.__doc__ or "").strip() or "(no description)", ""]
        out += _collection_lines(name, cls) + [""]
    out += ["## Functions", ""]
    for name in groups["function"]:
        out += _function_block(name, getattr(module, name))
    out += ["## Classes", ""]
    for name in groups["class"]:
        cls = getattr(module, name)
        if cls in hidden:
            continue
        out += [f"### {name}", "", (cls.__doc__ or "").strip() or "(no description)", ""]
        out += _member_lines(cls) + [""]
    out += ["## Errors", ""]
    out += [f"- `{name}`: {_summary(getattr(module, name).__doc__ or '')}" for name in groups["exception"]] + [""]
    if groups["value"]:
        out += ["## Values", ""] + [f"- `{name}` = {getattr(module, name)!r}" for name in groups["value"]] + [""]
    return "\n".join(out).rstrip() + "\n"


def _brief(text: str, limit: int = 84) -> str:
    """The first sentence of a description, cut at a word when it is longer than `limit`."""
    first = text.strip().split("\n\n")[0].replace("\n", " ")
    sentence = first.split(". ")[0].rstrip(".")
    if len(sentence) <= limit:
        return sentence
    return sentence[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def _index(module: Any) -> str:
    """What sdk has, one short line each: enough to pick a name, which mx.help then explains."""
    lines = [(module.__doc__ or "").strip(), "",
             "One line per name. mx.help('sdk.<name>') gives a function's signature and manual or a class's "
             "members, mx.help('sdk.<Class>.<member>') one member, mx.help('sdk.*') every signature.", ""]
    names = _public(sorted(dir(module)))
    hidden = _collection_classes(module)
    for title, kind in (("Collections (c[key], c.get(key), key in c, len(c), iteration, c(pattern) to list)", "collection"),
                        ("Functions", "function"), ("Classes", "class"), ("Errors", "exception")):
        lines.append(title)
        for name in names:
            value = getattr(module, name)
            if _kind(value, module) != kind or value in hidden:
                continue
            if kind == "collection":
                text = type(value).__doc__ or ""
            else:
                text = _split(value.__doc__)[1] if kind == "function" else (value.__doc__ or "")
            lines.append(f"  {name}: {_brief(text)}")
    return "\n".join(lines)


def _members(module: Any, owner: Any) -> dict[str, Any]:
    """What `owner` (the module, a class, a collection) offers, by name and as defined.

    A property is not read, so a page never depends on the scene. What comes with Python (an exception's args,
    a tuple's count) is left out: it differs between the Pythons that 3ds Max embeds.
    """
    if owner is module:
        found = dict(vars(module))
    else:
        found = {}
        for cls in reversed((owner if inspect.isclass(owner) else type(owner)).__mro__):
            if cls.__module__ != "builtins":
                found.update(vars(cls))
    return {name: value for name, value in found.items() if not name.startswith("_") or name in COLLECTION_MEMBERS}


def help_text(module: Any, path: str) -> str:
    """mx.help("sdk"), mx.help("sdk.*"), mx.help("sdk.create"), mx.help("sdk.Node"), mx.help("sdk.Node.pos")."""
    parts = path.split(".")[1:]
    if not parts:
        return _index(module)
    if parts == ["*"]:
        lines = [(module.__doc__ or "").strip(), ""]
        hidden = _collection_classes(module)
        for name in _public(sorted(dir(module))):
            value = getattr(module, name)
            kind = _kind(value, module)
            if kind == "function":
                signatures, text = _split(value.__doc__)
                lines.append(f"{signatures[0] if signatures else name}: {_summary(text)}")
            elif kind == "collection":
                lines.append(f"collection {name}: {_summary(type(value).__doc__ or '')}")
            elif kind in ("class", "exception") and value not in hidden:
                lines.append(f"{kind} {name}: {_summary(value.__doc__ or '')}")
        return "\n".join(lines)
    owner: Any = module
    for index, part in enumerate(parts):
        members = _members(module, owner)
        if part not in members:
            names = _public(sorted(members))
            close = difflib.get_close_matches(part, names, n=1)
            where = ".".join(["sdk"] + parts[:index])
            raise LookupError(f"{'.'.join(['sdk'] + parts[:index + 1])} does not exist"
                              + (f"; did you mean {where}.{close[0]}?" if close else
                                 f"; {where} has: {', '.join(names)}" if names else f"; {where} has no members"))
        parent, owner = owner, members[part]
    name = parts[-1]
    if _is_collection(module, owner):
        cls = type(owner)
        return "\n".join([f"collection {name}: {(cls.__doc__ or '').strip()}", ""] + _collection_lines(name, cls))
    if inspect.isclass(owner):
        return "\n".join([f"class {name}: {(owner.__doc__ or '').strip()}", ""] + _member_lines(owner))
    if isinstance(owner, property):
        kind = _property_type(parent if inspect.isclass(parent) else type(parent), name, owner)
        settable = "settable" if owner.fset is not None else "read-only"
        return (f".{name}" + (f" -> {kind}" if kind else "") + f" ({settable})\n\n{_property_doc(owner)}").strip()
    if _kind(owner) == "value":
        return f"{name} ({type(owner).__name__}): a value to read in a script, sdk.{name}"
    signatures, text = _split(getattr(owner, "__doc__", None))
    return "\n".join(signatures + ["", text]).strip() if signatures or text else f"{name}(...)"


# ── The reference where there is no _mx ──────────────────────────

_VALUES = {"str": str, "int": int, "float": float, "bool": bool}


def dump(module: Any) -> dict[str, Any]:
    """What documents the module, as data by public name; "" is the module's own docstring.

    A function is its docstring, a class its docstring, bases and members, a collection the name of its class and
    a value the name of its type. A method is its docstring too, a property its type, docstring and `settable`.
    """
    def refuse(name: str, what: str) -> None:
        raise TypeError(f"{name} is neither {what}; the reference has no form for it")

    def described(cls: type, name: str, member: Any) -> Any:
        if isinstance(member, property):
            return {"type": _property_type(cls, name, member), "settable": member.fset is not None,
                    "doc": _property_doc(member)}
        if not callable(member) or inspect.isclass(member):
            refuse(f"{cls.__name__}.{name}", "a method nor a property")
        return _unions(member.__doc__ or "")

    data: dict[str, Any] = {"": module.__doc__ or ""}
    for name in _public(sorted(dir(module))):
        value = getattr(module, name)
        kind = _kind(value, module)
        if kind == "function":
            data[name] = _unions(value.__doc__ or "")
        elif kind == "collection":
            data[name] = {"collection": type(value).__name__}
        elif kind == "value":
            if type(value).__name__ not in _VALUES:
                refuse(name, "a collection nor a plain value")
            data[name] = {"value": type(value).__name__}
        else:
            bases = [base.__name__ for base in value.__bases__ if base.__module__ == module.__name__]
            data[name] = {"doc": value.__doc__ or "",
                          "bases": bases or (["Exception"] if kind == "exception" else []),
                          "members": {member: described(value, member, vars(value)[member])
                                      for member in sorted(_members(module, value)) if member in vars(value)}}
    return data


def load(data: dict[str, Any]) -> ModuleType:
    """A module documented as dump() found it: what reads _mx in this file reads it alike."""
    module = ModuleType("_mx", data[""])

    def documented(doc: str) -> Any:
        def stand_in(*_: Any, **__: Any) -> None:
            """Replaced below."""

        stand_in.__doc__ = doc
        return stand_in

    def member(entry: Any) -> Any:
        if isinstance(entry, str):
            return documented(entry)
        return property(documented(f"(self) -> {entry['type']}" if entry["type"] else ""),
                        documented("") if entry["settable"] else None, doc=entry["doc"])

    def made(name: str) -> type:
        if name not in vars(module):  # a class can be asked for early, as another's base or as a collection's
            entry = data[name]
            setattr(module, name, type(name, tuple(made(base) if base in data else Exception for base in entry["bases"]), {
                "__module__": module.__name__, "__doc__": entry["doc"],
                **{key: member(value) for key, value in entry["members"].items()}}))
        return getattr(module, name)

    for name, entry in data.items():
        if isinstance(entry, str):
            if name:
                setattr(module, name, documented(entry))
        elif "collection" in entry:
            setattr(module, name, made(entry["collection"])())
        elif "value" in entry:
            setattr(module, name, _VALUES[entry["value"]]())
        else:
            made(name)
    return module


@lru_cache(maxsize=1)
def _carried(_written: int) -> ModuleType:
    return load(json.loads(DATA.read_text(encoding="utf-8")))


def carried() -> ModuleType:
    """The sdk's documentation as the package carries it, read again once it was written anew."""
    return _carried(DATA.stat().st_mtime_ns)


def outdated(module: Any) -> list[str]:
    """The names that the package's data documents otherwise than the module does."""
    now = dump(module)
    kept = json.loads(DATA.read_text(encoding="utf-8")) if DATA.is_file() else {}
    return sorted(name or "sdk" for name in {**now, **kept} if now.get(name) != kept.get(name))


# ── Conventions ──────────────────────────────────────────────────
# native/mx/mx_common.h states the rules every sdk name follows. lint() checks the
# ones a walk over the loaded module can see.

# What every wrapper of a plugin object offers (Node, Modifier, Material, Texmap,
# Controller, Effect, Object and their subclasses). A class binds what is its own; the
# rest is bound once for all of them (native/mx/mx_plugins.cpp, the object protocol).
OBJECT_MEMBERS = ("handle", "exists", "class_name", "class_info", "params", "interfaces", "interface", "references")

# A name has one shape: a property on every class that has it, or a method on every
# one. These are different things that share a word.
HOMONYMS = {
    "edges": "Viewport.edges is the edged-faces display flag; Poly.edges() lists the cage's edges",
    "frame": "Key.frame is a time; Viewport.frame() fits nodes in the view",
    "keys": "Params.keys() is dict's; Track.keys are the animation keys",
    "open": "Group.open is a state; Spline.open() is an edit, with close()",
    "value": "Key.value is the key's own value; Track.value(frame) evaluates the track",
}

# An annotation that says nothing about the value is not allowed: `object`, or a bare
# dict, list or tuple as a result. The only exceptions are the values named here, which
# have no fixed shape because they pass through whatever something outside _mx gives;
# each entry says what that is. An entry whose signature has since been typed is itself
# a finding.
DYNAMIC: dict[str, str] = {
    "native()": "the reply of whichever bridge handler is named",
    "Interface.call()": "what the published function returns",
    "Macro.run()": "what the macroscript evaluates to",
}

_OBJECT = re.compile(r"\bobject\b")
_BARE_RESULTS = frozenset({"dict", "list", "tuple"})

# A report is a dict whose description ends with its top-level keys: "Keys: {'a', 'b', 'c'?}."
# A ? follows a key that is not always there. Such a dict says what it holds, so it is
# not counted as untyped, and the live sweep (scripts/live/run_sdk_sweep.py) compares the
# list with what the call returns.
_KEYS = re.compile(r"Keys: \{([^{}]*)\}")
_KEY = re.compile(r"'([^']+)'(\?)?")


def report_keys(text: str | None) -> tuple[set[str], set[str]] | None:
    """(keys always there, keys sometimes there) that a description names, or None when it names none."""
    match = _KEYS.search(text or "")
    if not match:
        return None
    required: set[str] = set()
    optional: set[str] = set()
    for name, mark in _KEY.findall(match.group(1)):
        (optional if mark else required).add(name)
    return (required, optional) if required or optional else None


def _untyped(annotations: str, result: str, text: str = "") -> str:
    """Why a signature's annotations are untyped, or "" when they say what the values are."""
    why = []
    count = len(_OBJECT.findall(annotations))
    if count:
        why.append("`object`" + (f" x{count}" if count > 1 else ""))
    bare = result.strip()
    if bare in _BARE_RESULTS and not (bare == "dict" and report_keys(text)):
        why.append(f"a bare {bare} result")
    return " and ".join(why)


def _signature_untyped(signature: str, text: str = "") -> str:
    _, arrow, result = signature.rpartition(" -> ")
    return _untyped(signature, result if arrow else "", text)


def lint(module: Any) -> dict[str, list[str]]:
    """Where the module departs from the conventions, by rule: one line per finding.

    doc: a function, class, property or method without a description.
    object: a plugin-object wrapper (a class with params) that lacks one of OBJECT_MEMBERS.
    shape: a name that is a property on one class and a method on another (HOMONYMS excepted).
    collection: a collection that lacks one of COLLECTION_MEMBERS, whose listing call takes a
        pattern but not first, or a function that does a collection's work (a singular beside its
        plural: node() beside nodes).
    node: a member the node outside 3ds Max has (mx/_node.py) that sdk.Node lacks, either way round.
    untyped: a signature with an untyped annotation that DYNAMIC does not name. A dict result
        whose description names its keys (report_keys) is a report, not an untyped value.
    """
    found: dict[str, list[str]] = {"doc": [], "object": [], "shape": [], "collection": [], "node": [], "untyped": []}
    shapes: dict[str, dict[str, list[str]]] = {}

    def note_untyped(where: str, why: str) -> None:
        if why and where not in DYNAMIC:
            found["untyped"].append(f"{where}: {why}")
        elif not why and where in DYNAMIC:
            found["untyped"].append(f"{where}: is typed now; take it out of DYNAMIC")

    names = _public(sorted(dir(module)))
    collections = [name for name in names if _is_collection(module, getattr(module, name))]
    for name in names:
        value = getattr(module, name)
        kind = _kind(value, module)
        if kind == "collection":
            cls = type(value)
            missing = [member for member in COLLECTION_MEMBERS if not hasattr(cls, member)]
            if missing:
                found["collection"].append(f"{name}: lacks {', '.join(missing)}")
            # The call is the collection's listing; its other members are linted with its class below.
            signatures, text = _split(getattr(vars(cls).get("__call__"), "__doc__", None))
            if not text:
                found["doc"].append(f"{name}(): no description")
            if signatures:
                note_untyped(f"{name}()", _signature_untyped(signatures[0], text))
                params_match = re.search(r"\(([^)]*)\)", signatures[0])
                if params_match:
                    param_names = [
                        p.strip().split(":", 1)[0].split("=", 1)[0].lstrip("*").strip()
                        for p in params_match.group(1).split(",")
                        if p.strip()
                    ]
                    if param_names and param_names[0] == "self":
                        param_names = param_names[1:]
                    if "pattern" in param_names and param_names[0] != "pattern":
                        found["collection"].append(
                            f"{name}(): pattern must be the first parameter (got {param_names[0]} first)")
        elif kind == "function":
            signatures, text = _split(value.__doc__)
            if not text:
                found["doc"].append(f"{name}(): no description")
            note_untyped(f"{name}()", _signature_untyped(signatures[0], text) if signatures else "")
            # Lookup, listing and creation belong to the collection, never to a function beside it.
            for plural in (name + "s", name + "es"):
                if plural in collections:
                    found["collection"].append(
                        f"{name}(): {plural} is a collection; use {plural}[key], {plural}(...) or {plural}.new(...)")
        elif kind in ("class", "exception"):
            if not (value.__doc__ or "").strip():
                found["doc"].append(f"{name}: no description")
            if kind == "exception":
                continue
            if hasattr(value, "params"):
                missing = [member for member in OBJECT_MEMBERS if not hasattr(value, member)]
                if missing:
                    found["object"].append(f"{name}: lacks {', '.join(missing)}")
            for member in _public(sorted(vars(value))):
                attribute = vars(value)[member]
                if isinstance(attribute, property):
                    shape = "property"
                    if not _property_doc(attribute):
                        found["doc"].append(f"{name}.{member}: no description")
                    kind_text = _property_type(value, member, attribute)
                    note_untyped(f"{name}.{member}", _untyped(kind_text, kind_text, _property_doc(attribute)))
                elif callable(attribute) and not inspect.isclass(attribute):
                    shape = "method"
                    signatures, text = _split(getattr(attribute, "__doc__", None))
                    if not text:
                        found["doc"].append(f"{name}.{member}(): no description")
                    note_untyped(f"{name}.{member}()", _signature_untyped(signatures[0], text) if signatures else "")
                else:
                    continue
                shapes.setdefault(member, {}).setdefault(shape, []).append(name)
    # One node type: what the node outside 3ds Max offers (mx/_node.py), sdk.Node offers too,
    # and the outside node offers nothing else.
    sdk_node = getattr(module, "Node", None)
    if inspect.isclass(sdk_node):
        from . import _node

        found["node"] += [f"Node: lacks {member}, which mx.Node has (NODE_MEMBERS)"
                          for member in _node.NODE_MEMBERS if not hasattr(sdk_node, member)]
        found["node"] += [f"mx.Node.{member}: not on sdk.Node; a script using it runs only outside 3ds Max"
                          for member in _public(sorted(vars(_node.Node))) if not hasattr(sdk_node, member)]
    for member, by_shape in sorted(shapes.items()):
        if len(by_shape) > 1 and member not in HOMONYMS:
            found["shape"].append(f"{member}: a property on {', '.join(by_shape['property'])} and a method on "
                                  f"{', '.join(by_shape['method'])}")
    return found


def check(module: Any) -> list[str]:
    """What has to be fixed before the reference is written; [] when the module follows the conventions."""
    found = lint(module)
    return [f"{rule}: {line}" for rule in ("doc", "object", "shape", "collection", "node", "untyped")
            for line in found[rule]]


def write(module: Any, path: str, title: str = "sdk", data: str = "") -> dict[str, Any]:
    """Write the reference to `path` and, for carried(), what it is made of to `data`.

    Nothing is written while the module breaks a convention. Returns {"build", "chars", "problems"}; problems is
    check()'s list, empty when the files were written.
    """
    problems = check(module)
    text = "" if problems else reference(module, title)
    if text:
        files = {path: text}
        if data:
            files[data] = json.dumps(dump(module), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        for name, content in files.items():
            with open(name, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
    return {"build": getattr(module, "BUILD", "?"), "chars": len(text), "problems": problems}
