"""Run one mx script: captured print(), a `result` variable, the tool-call trace and a time limit.

Shared by run_python in the MCP server and by maxmcp.inmax inside 3ds Max, so a script
behaves the same wherever it runs.
"""

from __future__ import annotations

import __future__
import ast
import builtins
import contextlib
import ctypes
import dis
import re
import sys
import threading
import time
import traceback
from difflib import get_close_matches
from typing import Any, Callable, ContextManager, Optional

from . import _runtime
from ._node import Node
from ._runtime import MaxToolError, Rollback

OUTPUT_LIMIT = 20_000
WARNING_LIMIT = 20
SLOW_MS = 1000  # a call this long is named with its time
HELD_S = 10  # a script that kept 3ds Max from its user this long, one long call aside, hears of it


def plain(value: Any, depth: int = 0) -> Any:
    """A JSON-safe copy of a script's result; Nodes become {name, handle}."""
    if depth > 20:
        return repr(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Node):
        return {"name": value.name, "handle": value.handle}
    if type(value).__module__ == "_mx" and type(value).__name__ == "Node":
        try:
            return {"name": value.name, "handle": value.handle}
        except Exception:  # noqa: BLE001 - a deleted sdk node
            return repr(value)
    if isinstance(value, dict):
        return {str(k): plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain(v, depth + 1) for v in value]
    return repr(value)


class Stopped(BaseException):
    """Raised in a script that the user of 3ds Max stopped."""


def _checkpoint() -> None:
    """Entering a function is where Python raises what another thread asked it to."""


class _Interrupter:
    """Raise TimeoutError in the script thread after the deadline, or what beat() returns, never inside a tool call."""

    def __init__(self, thread_id: int, run: Any, deadline: float, beat: Callable[[], Optional[type]] | None = None):
        self.thread_id, self.run, self.deadline, self.beat = thread_id, run, deadline, beat
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        end: type | None = None
        while not self.done.wait(min(0.25, max(0.02, self.deadline - time.monotonic()))):
            if self.beat is not None:
                end = self.beat() or end
            if time.monotonic() >= self.deadline:
                end = end or TimeoutError
            if end is not None and not self.run.in_call:
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self.thread_id), ctypes.py_object(end))
                return

    def __enter__(self) -> "_Interrupter":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        # What the thread raised at the last moment comes out here, while the undo step is still open to take it.
        self.done.set()
        self.thread.join()
        _checkpoint()


_FUTURE_FLAGS = 0
for _feature in __future__.all_feature_names:
    _FUTURE_FLAGS |= getattr(__future__, _feature).compiler_flag


def _calls(trace: list[dict[str, Any]]) -> str:
    """The tool calls of a run on one line: "create_object x46 (2 failed), contact_check 1.3s"."""
    order: dict[str, list[dict[str, Any]]] = {}
    for entry in trace:
        order.setdefault(entry["tool"], []).append(entry)
    parts = []
    for tool, entries in order.items():
        text = tool if len(entries) == 1 else f"{tool} x{len(entries)}"
        failed = sum(not entry["ok"] for entry in entries)
        if failed:
            text += " (failed)" if len(entries) == 1 else f" ({failed} failed)"
        spent = sum(entry["ms"] for entry in entries)
        if spent >= SLOW_MS:
            text += f" {spent / 1000:.1f}s"
        parts.append(text)
    return ", ".join(parts)


def _units(statements: list[ast.stmt]) -> list[list[ast.stmt]]:
    """The top-level statements in the parts that are kept or undone whole: those that share a line
    (`a = f(); b = g(a)`) are one, so "line 3 was undone" is true of all of line 3."""
    units: list[list[ast.stmt]] = []
    for statement in statements:
        if units and statement.lineno <= (units[-1][-1].end_lineno or 0):
            units[-1].append(statement)
        else:
            units.append([statement])
    return units


def _lines(first: int, last: int) -> str:
    return f"line {first}" if last <= first else f"lines {first}-{last}"


def _did_you_mean(exc: BaseException, text: str, namespace: dict[str, Any]) -> str:
    """". Did you mean 'nodes'?" for a name or an attribute that is nearly one there is, or ""."""
    known: list[str] = []
    wanted = None
    if isinstance(exc, NameError):
        wanted = re.search(r"name '(\w+)' is not defined", text)
        its = namespace.get("__builtins__", builtins)
        known = [*namespace, *(its if isinstance(its, dict) else dir(its))]
    elif isinstance(exc, AttributeError):
        wanted = re.search(r"has no attribute '(\w+)'", text)
        owner = getattr(exc, "obj", None)
        if owner is None:  # Python 3.9 keeps only the text, and of what that names just a module can be found
            module = re.match(r"module '([\w.]+)'", text)
            owner = sys.modules.get(module.group(1)) if module else None
        try:
            known = [] if owner is None else dir(owner)
        except Exception:  # noqa: BLE001 - an object that cannot list itself gets no suggestion
            known = []
    if wanted is None or "did you mean" in text.lower():
        return ""
    close = get_close_matches(wanted.group(1), known, n=1, cutoff=0.7)
    return f". Did you mean {close[0]!r}?" if close else ""


def execute(
    code: str,
    namespace: dict[str, Any],
    timeout_s: float,
    *,
    transaction: Callable[[], ContextManager[Any]] | None = None,
    beat: Callable[[], Optional[type]] | None = None,
) -> dict[str, Any]:
    """Run `code` in `namespace`, whose print() this replaces. Returns the run_python reply.

    The caller may pass the same namespace again: a script goes on with the variables, imports and functions of
    the ones before it. `result` is the reply's only when this script sets it.

    The script runs one top-level statement at a time (those on one line together). transaction() wraps the run, e.g. one
    undo step; it must re-raise the script's exception. When it has mark(), that is called
    before each statement, so a failure can take back the failing statement alone: the ones
    before it are done, the way a Blender script leaves what it built.
    beat(), for a script that holds 3ds Max's own thread, is called from another one every quarter second; an
    exception type it returns ends the script.
    """
    if not code.strip():
        return {"status": "error", "error": "code is empty"}
    printed: list[str] = []
    size = 0

    def capture_print(*values: Any, sep: str = " ", end: str = "\n", **_: Any) -> None:
        nonlocal size
        text = sep.join(str(v) for v in values) + end
        if size < OUTPUT_LIMIT:
            printed.append(text[: OUTPUT_LIMIT - size])
        size += len(text)

    builtins_ = namespace.get("__builtins__")
    # exec() leaves the interpreter's own builtins in a namespace that brought none: never write to those.
    if isinstance(builtins_, dict) and builtins_ is not vars(builtins):
        builtins_["print"] = capture_print
    namespace["print"] = capture_print

    try:
        whole = compile(code, "<script>", "exec")
        units = _units(ast.parse(code, "<script>").body)
    except SyntaxError as exc:
        return {"status": "error", "error": f"SyntaxError: {exc.msg} (line {exc.lineno}). Nothing ran.",
                "code": "SCRIPT_ERROR", "details": {"line": exc.lineno, "source": (exc.text or "").rstrip()}}
    earlier = namespace.get("result")
    sets_result = any(i.opname == "STORE_NAME" and i.argval == "result" for i in dis.get_instructions(whole))
    # `from __future__ import ...` reaches the statements after it only through their flags.
    flags = whole.co_flags & _FUTURE_FLAGS

    timeout_s = max(1.0, min(float(timeout_s), 3600.0))
    started = time.monotonic()
    run = _runtime.begin_run(started + timeout_s)

    def report() -> dict[str, Any]:
        output = "".join(printed)
        if size > OUTPUT_LIMIT:
            output += f"\n... output truncated ({size} characters printed)"
        summary: dict[str, Any] = {"output": output}
        if run.trace:
            summary["calls"] = _calls(run.trace)
        held = time.monotonic() - started
        if beat is not None and held - max((entry["ms"] for entry in run.trace), default=0) / 1000 >= HELD_S:
            run.warnings.append(f"This script kept 3ds Max to itself for {held:.0f} s: its user and other agents had to "
                                "wait. Send long work as several shorter scripts; variables stay between them.")
        if run.warnings:
            summary["warnings"] = run.warnings[:WARNING_LIMIT]
        if run.images:
            summary["images"] = list(run.images)
        return summary

    def finished() -> dict[str, Any]:
        summary = report()
        if "result" in namespace and (sets_result or namespace["result"] is not earlier):
            summary["result"] = plain(namespace["result"])
        return summary

    step = (transaction or contextlib.nullcontext)()
    mark = getattr(step, "mark", None)
    running: list[ast.stmt] = []
    try:
        with step, _Interrupter(threading.get_ident(), run, run.deadline, beat):
            for running in units:
                if mark is not None:
                    mark()
                exec(compile(ast.Module(running, []), "<script>", "exec", flags=flags, dont_inherit=True), namespace)
    except Rollback:
        return {**finished(), "rolled_back": True}
    except BaseException as exc:  # noqa: BLE001 - report every script failure, including the timeout
        if isinstance(exc, KeyboardInterrupt):
            raise
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<script>"]
        line = frames[-1].lineno if frames else (running[0].lineno if running else None)
        lines = code.splitlines()
        source = lines[line - 1].strip() if line and line <= len(lines) else ""
        details: dict[str, Any] = {"line": line, "source": source, **report()}
        if running:
            details["statement"] = [running[0].lineno, running[-1].end_lineno or running[-1].lineno]
        reply_code = "SCRIPT_ERROR"
        if isinstance(exc, MaxToolError):
            reply_code = exc.code
            details["tool"] = exc.tool
            if exc.hint:
                details["hint"] = exc.hint
        if isinstance(exc, Stopped):
            where = f" at script line {line}" if line else ""
            details["hint"] = "Ask what they want before you send it again."
            return {"status": "error", "error": f"The user pressed Esc in 3ds Max, which stopped the script{where}.",
                    "code": "STOPPED_BY_USER", "details": plain(details)}
        text = str(exc) or (f"time limit of {timeout_s:g} s reached" if isinstance(exc, TimeoutError) else "")
        if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str) and " " in exc.args[0]:
            text = exc.args[0]  # str() of a KeyError quotes and escapes its message
        text += _did_you_mean(exc, text, namespace)
        if isinstance(exc, SystemExit):
            # sys.exit(), exit(), or quitMax, which pymxs raises as SystemExit. It never leaves
            # here: whatever runs the script would answer it by ending the process on the spot,
            # and inside 3ds Max that is exit() with no shutdown.
            text = text or "0"
            details["hint"] = ("A script cannot end the process it runs in. After quitMax, 3ds Max "
                               "closes by itself once the script has returned.")
        message = f"{type(exc).__name__}: {text}" + (f" (script line {line})" if line else "")
        return {"status": "error", "error": message, "code": reply_code, "details": plain(details)}
    finally:
        _runtime.end_run()
    return finished()


def outcome(first: int, last: int, changed: bool, one_step: bool = True) -> str:
    """What a failed script left behind and how to go on, when only the failing statement was undone."""
    failed = _lines(first, last)
    if first <= 1:
        return "Nothing was changed."
    before = _lines(1, first - 1)
    if not changed:
        return f"Nothing was changed in the scene. The variables of {before} are defined."
    step = " as one undo step" if one_step else ""
    return (f"What {before} did is done and stays in the scene{step}, and its variables are defined. "
            f"Only {failed} {'was' if last <= first else 'were'} undone. Fix that and send the script from line "
            f"{first} on; do not repeat what ran.")
