"""Core of the mx Python API: call any 3dsmax-mcp tool from Python (the node type is in _node).

Every call goes through the same validation, guards, undo handling and readback as
the MCP tools. Tool results come back as plain dicts and lists; failures raise
MaxToolError with the tool's error code and hint.
"""

from __future__ import annotations

import inspect
import re
import sys
import threading
import time
from difflib import get_close_matches
from importlib import import_module
from typing import Any, Callable

from . import _natural

# A script calling run_python would start a script inside a script.
_BLOCKED = frozenset({"run_python"})
# The tools that choose a 3ds Max: a client of the MCP server calls them itself, and inside 3ds Max there are none.
# The manuals leave them out, so that they are the same text in both.
_ROUTING = frozenset({"list_max_instances", "select_max_instance", "get_selected_max_instance", "release_max_instance"})

Backend = Callable[[str, dict[str, Any]], dict[str, Any]]
_backend: Backend | None = None
_local = threading.local()


class MaxToolError(RuntimeError):
    """A tool call failed. `code` is the tool's error code (BAD_PARAM, NOT_FOUND, ...)."""

    def __init__(self, tool: str, error: dict[str, Any] | None, hint: dict[str, Any] | None = None):
        error = error or {}
        self.tool = tool
        self.code = str(error.get("code") or "ERROR")
        self.message = str(error.get("message") or "tool call failed")
        self.retryable = bool(error.get("retryable"))
        self.details = error.get("details")
        self.hint = hint
        text = f"{tool}: [{self.code}] {self.message}"
        if hint and hint.get("message"):
            text += f" (hint: {hint['message']})"
        super().__init__(text)


def set_backend(backend: Backend | None) -> None:
    """Route calls to `backend(tool, arguments) -> ToolEnvelope dict`; None restores the registry.

    A backend may also provide describe(name) -> (signature text, manual, inspect.Signature
    or None) | None and names() -> iterable of tool names, for mx.help and mx.tools.
    """
    global _backend
    _backend = backend


def _registry() -> Any:
    """This process's ToolRegistry: the MCP server's, or maxmcp.inmax's inside 3ds Max."""
    return import_module("..server", __package__).registry


def _source(method: str) -> Any:
    """The backend when it provides `method`, else the registry."""
    return _backend if _backend is not None and hasattr(_backend, method) else _registry()


class Run:
    """One script run on this thread: its deadline, call trace, warnings, and whether a call is in flight."""

    def __init__(self, deadline: float | None):
        self.deadline = deadline
        self.trace: list[dict[str, Any]] = []
        # What the bridge said beside a call's result (an open dialog, a retargeted Max, a
        # script that ran with prompts shown). A script sees only results, so the run keeps these.
        self.warnings: list[Any] = []
        # Image files to hand back with the reply (renders, captures), so they need no second call.
        self.images: list[str] = []
        self.in_call = False


class Rollback(BaseException):
    """What rollback() raises: the script ends here and everything it changed is undone."""


def rollback() -> None:
    """End the script and undo everything it changed: for trying something out.

    Prints, `result` and images shown before it still come back with the reply.
    """
    raise Rollback()


def warn(text: str) -> None:
    """Say something beside the script's result, once."""
    run = getattr(_local, "run", None)
    if run is not None and text not in run.warnings:
        run.warnings.append(text)


def begin_run(deadline: float | None = None) -> Run:
    """Start recording calls made on this thread (run_python)."""
    _local.run = Run(deadline)
    return _local.run


def end_run() -> None:
    _local.run = None


IMAGE_LIMIT = 4


def show(image: Any = None, reference: Any = None, crop: Any = None) -> bool:
    """Return an image with this script's reply, so you see it: show() is a capture of the scene.

    mx.show(shot, "C:/refs/photo.jpg")                   the two as one picture, the reference right or below
    mx.show(shot, "C:/refs/photo.jpg", crop=(0, .5, .5, 1))   the same part of both, enlarged
    mx.show("C:/refs/plan.png", crop=(.5, 0, 1, .5))     one part of a drawing, to read it

    image: a path, or a tool result holding one: a capture or render with a `file`, or a result
    that wraps one under `capture` (agent_viewport capture) or `render` (render_setup). Captures
    and renders made through mx show themselves, so this is for the rest. reference: another image, a photo or an
    earlier render; the pair takes the place of the image alone. crop: left, top, right, bottom as fractions of the
    picture, 0-1 from its top left. At most four images per script are returned;
    False when this one is not (no script is running, the limit is reached, or it is not a path).
    """
    if image is None:
        image = import_module(".view", __package__).capture(show=False)
    path = _image_path(image)
    run = getattr(_local, "run", None)
    if run is None or not isinstance(path, (str, bytes)) and not hasattr(path, "__fspath__"):
        return False
    text = str(path)
    if reference is not None or crop is not None:
        other = _image_path(reference)
        if reference is not None and other is None:
            raise ValueError("reference holds no image; give a path, or the result of a render or a capture")
        text = import_module(".view", __package__).picture([path] if other is None else [path, other], crop)
        if other is not None and str(path) in run.images:
            run.images.remove(str(path))
    if text in run.images:
        return True
    if len(run.images) >= IMAGE_LIMIT:
        return False
    run.images.append(text)
    return True


def _image_path(image: Any) -> Any:
    """The image path in a path or a tool result; agent_viewport and render_setup nest theirs."""
    if not isinstance(image, dict):
        return image
    if image.get("file"):
        return image["file"]
    for key in ("capture", "render"):
        inner = image.get(key)
        if isinstance(inner, dict) and inner.get("file"):
            return inner["file"]
    return None


def call(tool: str, /, *args: Any, **arguments: Any) -> Any:
    """Run one tool by name and return its result; raise MaxToolError on failure.

    `tool` is positional-only, so a tool may take an argument named `tool` (invoke_tool).
    Nodes, tuples and everyday argument names are fitted to what the tool takes (mx/_natural.py).
    """
    if tool in _BLOCKED:
        raise MaxToolError(tool, {"code": "BAD_PARAM", "message": f"{tool} cannot be called from mx"})
    run = getattr(_local, "run", None)
    if run is not None and run.deadline is not None and time.monotonic() > run.deadline:
        raise TimeoutError("run_python time limit reached; no further tool calls were made")
    try:
        arguments = _natural.adapt(_signature(tool), args, arguments)
    except TypeError as exc:
        raise MaxToolError(tool, {"code": "BAD_PARAM", "message": f"{tool}: {exc}"}) from None
    started = time.perf_counter()
    if run is not None:
        run.in_call = True
    try:
        envelope = (_backend or _registry())(tool, arguments)
    finally:
        if run is not None:
            run.in_call = False
    if run is not None:
        run.trace.append({"tool": tool, "ok": bool(envelope.get("ok")),
                          "ms": round((time.perf_counter() - started) * 1000)})
        for warning in envelope.get("warnings") or ():
            if isinstance(warning, str):  # an open dialog is 3ds Max's, said once however many tools ran
                entry: Any = warning if "open dialog(s)" in warning else f"{tool}: {warning}"
            else:
                entry = {"tool": tool, "warning": warning}
            if entry not in run.warnings:
                run.warnings.append(entry)
    if not envelope.get("ok"):
        raise MaxToolError(tool, envelope.get("error"), envelope.get("hint"))
    return _natural.result(envelope.get("result"))


def answers(tool: str, **arguments: Any) -> bool:
    """Whether a read-only question to a tool succeeds; its failure is an answer, not a failed call."""
    return bool((_backend or _registry())(tool, arguments).get("ok"))


def _signature(tool: str) -> Any:
    """The tool's Python signature, or None where it cannot be told (a stand-in backend, an unknown tool)."""
    source = _backend or _registry()
    if not hasattr(source, "describe"):
        return None
    try:
        if hasattr(source, "signature"):
            return source.signature(tool)
        described = _describe(tool)
    except Exception:  # noqa: BLE001 - the call itself reports what is wrong with the tool
        return None
    return described[2] if described is not None else None


def _describe(name: str) -> Any:
    """(signature text, manual, Python signature) of one tool, or None for an unknown name."""
    return _source("describe").describe(name)


def _names() -> set[str]:
    return set(_source("names").names())


def _groups() -> dict[str, tuple[str, list[str]]]:
    """Group name -> (what it covers, its tools), of the tools that have a manual here."""
    return {group: (description, [name for name in names if name not in _BLOCKED | _ROUTING])
            for group, (description, names) in _source("groups").groups().items()}


def _tool_help(name: str) -> str:
    signature, manual, _ = _describe(name)
    return f"{name}{signature}\n\n{manual}"


def _sdk_module() -> Any:
    """The sdk module inside 3ds Max, else None."""
    return sys.modules.get("_mx")


def _sdk_manual() -> Any:
    """What the pages about sdk are read from: the module inside 3ds Max, elsewhere its documentation in the package."""
    return _sdk_module() or import_module("._reference", __package__).carried()


def require_sdk(what: str) -> Any:
    """The sdk module, for a helper that needs the scene itself; an error outside 3ds Max."""
    module = _sdk_module()
    if module is None:
        raise MaxToolError(what, {"code": "UNSUPPORTED", "message": (
            f"{what} works on the scene itself, so it runs only in a script inside 3ds Max (ran_in: max)")})
    return module


def _helpers() -> dict[str, Any]:
    """The mx.* functions by name: what a script reaches for first."""
    package = import_module(__package__)
    out = {}
    for name in package.helper_names():
        value = getattr(package, name, None)
        if inspect.isfunction(value) and not name.startswith("_"):
            out[name] = value
    return out


def _helper_help(name: str, function: Any) -> str:
    # A default that only marks "not given" prints as its address, another one in every process.
    signature = re.sub(r"<object object at 0x[0-9A-Fa-f]+>", "...", str(inspect.signature(function)))
    return f"mx.{name}{signature}\n\n{inspect.getdoc(function) or ''}"


def _first_line(text: str | None) -> str:
    return (text or "").strip().split("\n", 1)[0]


def help(name: Any = "") -> str:  # noqa: A001 - mirrors Python's help() for tools
    """What mx offers, as text to print.

    help() lists every helper and every tool by group. help("modeling") lists one group with each
    tool's signature and summary. help(mx.box), help("box") or help("boolean_operation") is one
    manual. "sdk", "sdk.Node" and "sdk.Node.pos" document the sdk module inside 3ds Max.
    """
    if not isinstance(name, str):
        name = getattr(name, "__name__", "") or type(name).__name__
    name = name.strip()
    if name.startswith("mx."):
        name = name[3:]
    tool_alone = name.startswith("tools.")
    if tool_alone:
        name = name[6:]
    if name == "sdk" or name.startswith("sdk."):
        from . import _reference

        try:
            return _reference.help_text(_sdk_manual(), name)
        except LookupError as exc:
            raise MaxToolError(name, {"code": "NOT_FOUND", "message": str(exc)}) from None
    helpers = _helpers()
    groups = _groups()
    if not name:
        lines = ["mx helpers (mx.help(\"<name>\") is one's manual):\n  " + ", ".join(sorted(helpers)),
                 '\nTools by group, called as mx.<tool>(...) or mx.tools.<tool>(...). mx.help("<group>") lists one, '
                 'mx.find_tools("words") searches helpers, tools and sdk.']
        for group, (description, names) in groups.items():
            lines.append(f"\n{group}: {description}\n  " + ", ".join(names))
        return "\n".join(lines)
    if name in groups:
        description, names = groups[name]
        registry = _source("summary")
        lines = [f"{name}: {description}"]
        for tool in names:
            lines.append(f"\n{tool}{_describe(tool)[0]}\n  {registry.summary(tool)}")
        return "\n".join(lines)
    if name in helpers and not (tool_alone and name in _names()):
        text = _helper_help(name, helpers[name])
        if name in _names() - _BLOCKED:  # the helper's manual leaves the details to the tool's
            text += f"\n\nThe tool behind it, whose arguments mx.{name} takes too:\n\nmx.tools.{_tool_help(name)}"
        return text
    if name in _ROUTING or _describe(name) is None:
        raise MaxToolError(name, {"code": "NOT_FOUND", "message": (
            f"unknown tool {name!r}." + suggest(name) + " mx.help() lists every helper and tool.")})
    return _tool_help(name)


def suggest(name: str) -> str:
    """" Did you mean ...?" for a name mx does not have, or ""."""
    known = sorted((_names() - _BLOCKED - _ROUTING) | set(_helpers()))
    word = import_module("._search", __package__).MEANS.get(name.lower())
    close = [word] if word else []
    close += [match for match in get_close_matches(name, known, n=3, cutoff=0.6) if match not in close]
    return f" Did you mean {', '.join(close)}?" if close else ""


def _catalog() -> list[tuple[str, str, str, str]]:
    """(name as a script writes it, summary, full text, kind) of every helper, tool and sdk function."""
    entries = []
    helpers = _helpers()
    for name, function in helpers.items():
        doc = inspect.getdoc(function) or ""
        entries.append((f"mx.{name}", _first_line(doc), doc, "helper"))
    source = _source("groups")
    for group, (_, names) in _groups().items():
        for name in names:
            if name in helpers:
                continue
            entries.append((name, source.summary(name), f"{group.replace('_', ' ')} {source.doc(name)}", "tool"))
    return entries + import_module("._reference", __package__).catalog(_sdk_manual())


def find_tools(query: str, limit: int = 1) -> str:
    """Search helpers, tools and sdk by what you need: "scatter on a surface", "import fbx".

    Returns the manual of the best `limit` matches as text to print, and one line on each of the
    next ones.
    """
    ranked = import_module("._search", __package__).search(query, _catalog())
    if not ranked:
        return f'No tool matches {query!r}. Try other words; mx.help() lists every tool by group.'
    limit = max(1, min(int(limit), 10))
    rule = "\n\n" + "-" * 60 + "\n\n"
    text = rule.join(help(name) for name, _ in ranked[:limit])
    if ranked[limit:]:
        text += rule + "Also matching: " + "".join(
            f"\n  {name}: {summary[:140]}" for name, summary in ranked[limit:limit + 8])
    return text


class _Tools:
    """Every tool as a Python function: mx.tools.<name>(**arguments) -> result."""

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_") or name in _BLOCKED:
            raise AttributeError(name)

        def tool_function(*args: Any, **arguments: Any) -> Any:
            return call(name, *args, **arguments)

        tool_function.__name__ = name
        try:
            described = _describe(name)
        except Exception:
            described = None
        if described is not None:
            tool_function.__doc__ = described[1]
            if described[2] is not None:
                tool_function.__signature__ = described[2]  # type: ignore[attr-defined]
        return tool_function

    def __dir__(self) -> list[str]:
        return sorted(_names() - _BLOCKED)


tools = _Tools()


def maxscript(code: str) -> Any:
    """Run MAXScript (escape hatch) and return its result value."""
    return call("execute_maxscript", code=code)


def ms_value(value: Any) -> str:
    """A Python value as the MAXScript text the property tools take; strings pass unchanged."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)) and len(value) in (2, 3, 4) and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in value
    ):
        return "[" + ",".join(repr(v) for v in value) + "]"
    raise TypeError(f"cannot convert {value!r} to a MAXScript value; pass the MAXScript text as a string")


def node_name(target: Any) -> str:
    """The name of a node (mx.Node or sdk node) or a name string, for tools that target by name."""
    if isinstance(target, str):
        return target
    name = getattr(_natural.own(target), "name", None)
    return name if isinstance(name, str) else str(target)


def node_handle(target: Any) -> int | None:
    """The handle of a node (mx.Node or sdk node), for tools that take one; None for a name or a node without."""
    handle = None if isinstance(target, str) else getattr(_natural.own(target), "handle", None)
    return handle if isinstance(handle, int) and not isinstance(handle, bool) and handle else None
