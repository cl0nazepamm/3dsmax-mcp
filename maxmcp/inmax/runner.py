"""run_python inside 3ds Max: mx and sdk in-process, pymxs at hand, the script one undo step, kept line by line."""

from __future__ import annotations

import json
import sys
import time
from collections import OrderedDict
from typing import Any
from uuid import uuid4

from ..mx._runtime import Rollback
from . import binding, crew, selfcheck

UNDO_LABEL = "MCP run_python"


class _BridgeTooOld(Exception):
    """The bridge has no script_hold: the script falls back to SuperBegin grouping."""


class _HoldError(RuntimeError):
    """script_hold failed; code and message are the bridge's own when it gave them."""

    def __init__(self, action: Any, error: Any) -> None:
        text = error if isinstance(error, str) else json.dumps(error)
        if isinstance(error, str):
            try:
                error = json.loads(error)
            except ValueError:
                pass
        structured = error if isinstance(error, dict) else {}
        self.code = str(structured.get("code") or "")
        self.message = str(structured.get("message") or text)
        super().__init__(f"script_hold {action}: {text}")


def _script_hold(**args: Any) -> dict[str, Any]:
    request = json.dumps({"command": json.dumps(args), "type": "native:script_hold",
                          "requestId": uuid4().hex, "protocolVersion": 2})
    reply = json.loads(binding.bridge_call(request) or b"{}")
    if not reply.get("success"):
        error = reply.get("error")
        text = json.dumps(error) if not isinstance(error, str) else error
        if "Unknown command type" in text:
            raise _BridgeTooOld(text)
        raise _HoldError(args.get("action"), error)
    result = reply.get("result")
    return json.loads(result) if isinstance(result, str) and result else (result or {})


def _unrecorded(end: dict[str, Any], commit: bool) -> str:
    """What script_hold's end reply says the step could not roll back (or, committed, undo)."""
    fate = "cannot be undone" if commit else "was not rolled back"
    parts = []
    # Records lost in a step committed early matter to undo, never to rolling back the last step.
    if end.get("records_lost") or (commit and end.get("records_lost_earlier")):
        parts.append(
            "a full MAXScript gc() or a theHold.Cancel() in the script discarded undo records, so what the same line "
            f"changed before it through sdk or rt {fate}; use gc light:true inside a script")
    if end.get("left_suspended"):
        parts.append(
            "the script left the undo system suspended (theHold.Suspend() without Resume()), so what it "
            f"changed after that was never recorded and {fate}")
    return "; ".join(parts)


class ScriptStep:
    """What the script changes is one undo step; a failure takes back the failing statement alone.

    The bridge opens a hold for the script (script_hold), so raw pymxs and _mx edits are
    recorded too; each tool call steps out of it, since handlers refuse to join an open
    hold. mark(), before each top-level statement, starts that statement's own part of the
    step: when it raises, its part is rolled back and the parts before it are committed. The
    statements on one line are one part.
    rollback() takes back the whole step. An import, merge, undo, reset or fetch inside the
    script commits the step so far and opens a new one (`breaks`); a rollback also deletes what
    a file brought in. A bridge without marks rolls the whole script
    back, and an older one still groups only the tool calls (SuperBegin).
    """

    def __init__(self, rt: Any, label: str = UNDO_LABEL) -> None:
        self.rt, self.label = rt, label
        self.legacy = False
        self.breaks = 0
        # Statement parts: whether the bridge has them, and whether the step kept any.
        self.marks = True
        self.kept = False
        self.committed = False
        # Why the bridge could not close the step, when 3ds Max failed inside it.
        self.close_error = ""
        # What the step never recorded or no longer held when it closed: those edits
        # survive a rollback and cannot be undone.
        self.unrecorded = ""
        # The bridge's refusal to open the step: the script did not run.
        self.refused: _HoldError | None = None

    def __enter__(self) -> "ScriptStep":
        try:
            _script_hold(action="begin", label=self.label)
        except _HoldError as error:
            self.refused = error
            raise
        except _BridgeTooOld:
            self.legacy = True
            self.marks = False
            self.rt.theHold.SuperBegin()
        return self

    def mark(self) -> None:
        """The next top-level statement begins: what ran before it is done."""
        if not self.marks:
            return
        try:
            _script_hold(action="mark")
        except _HoldError as error:
            if error.code != "BAD_PARAM":
                raise
            self.marks = False  # a bridge from before marks

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        commit = exc_type is None
        if self.legacy:
            if commit:
                self.rt.theHold.SuperAccept(self.label)
            else:
                self.rt.theHold.SuperCancel()
            return False
        statement = not commit and self.marks and not issubclass(exc_type, Rollback)
        try:
            end = _script_hold(action="end", commit=commit, **({"scope": "statement"} if statement else {}))
            self.breaks = int(end.get("breaks") or 0)
            # Whether a step that closed early kept something; a bridge that does not say may have.
            self.committed = bool(end.get("committed", self.breaks > 0))
            self.kept = bool(end.get("kept")) or self.committed
            self.unrecorded = _unrecorded(end, commit)
        except RuntimeError as error:
            # A failed rollback must not hide the script's own error; a failed commit is the error.
            self.close_error = str(error)
            if commit:
                raise
        finally:
            # A reloaded core forgets the step: never leave Max holding.
            for _ in range(32):
                if not self.rt.theHold.Holding():
                    break
                if commit:
                    self.rt.theHold.Accept(self.label)
                else:
                    self.rt.theHold.Cancel()
        return False


# What the scripts of an agent defined: variables, imports and functions stay for its next script, the way they do in
# a console. An agent is a name within a session (an MCP server process). Only the agents heard last are kept.
_spaces: OrderedDict[str, dict[str, Any]] = OrderedDict()
SESSIONS_KEPT = 24
# The meshes as they were before an agent's failed script, until a script of it succeeds and is checked.
_unchecked: dict[str, Any] = {}


def _space(key: str) -> dict[str, Any]:
    space = _spaces.setdefault(key, {})
    _spaces.move_to_end(key)
    while len(_spaces) > SESSIONS_KEPT:
        _unchecked.pop(_spaces.popitem(last=False)[0], None)
    return space


def run_script(code: str, timeout_s: float = 300, label: str = "", session: str = "", agent: str = "") -> dict[str, Any]:
    """Run an mx script on Max's main thread with mx, sdk (_mx), rt (pymxs.runtime) and pymxs in scope.

    What it changes is one undo step. If it raises, the statements before the failing one stay
    done (ScriptStep). What it defines stays for the agent's next script either way.
    """
    import pymxs

    from .. import mx
    from ..mx import _node, _script
    from . import sdk as sdk_loader
    from .host import activate
    from .window import Window

    rt = pymxs.runtime
    if rt.theHold.Holding():
        return {"status": "error", "code": "USER_BUSY",
                "error": "3ds Max has an open undo operation; finish it, then run the script again."}
    activate()
    given: dict[str, Any] = {"__name__": "__mx_script__", "mx": mx, "rt": rt, "pymxs": pymxs}
    note = ""
    try:
        sdk = sdk_loader.load()
    except Exception as exc:  # noqa: BLE001 - the script still runs with mx
        sdk, note = None, f"sdk (_mx) did not load: {type(exc).__name__}: {exc}"
    if sdk is not None:
        given["sdk"] = sdk
        mx.sdk = sdk  # type: ignore[attr-defined]
    # With sdk the mx helpers return sdk nodes: one node type inside 3ds Max.
    _node.use_sdk(sdk)
    key = f"{session}/{agent}" if agent else session
    namespace = _space(key)
    namespace.update(given)
    crew.current = me = crew.member(session, agent)
    # After a failure the next script goes on from there, so its check covers what came before it too.
    turn = crew.Turn(sdk, me)
    begin = selfcheck.bounds(sdk) if sdk is not None and _unchecked.keys() - {key} else None
    watch = selfcheck.Watch(sdk, rt, _unchecked.pop(key, None), key)
    step = ScriptStep(rt, label or (f"{UNDO_LABEL} ({agent})" if agent else UNDO_LABEL))
    window = Window(rt, agent or "An AI agent")
    try:
        reply = _script.execute(code, namespace, timeout_s, transaction=lambda: step, beat=window.beat)
    finally:
        window.close()
    if step.refused is not None:
        # Nothing ran, so there is nothing to roll back: the refusal is the whole reply.
        return {"status": "error", "code": step.refused.code or "USER_BUSY", "error": step.refused.message}
    reply["ran_in"] = "max"
    if note:
        reply["note"] = note
    if reply.get("status") != "error" and not reply.get("rolled_back"):
        lines = watch.lines(reply.get("calls", ""))
        if lines:
            reply["check"] = lines
    if reply.get("status") == "error":
        if watch.before is not None:
            _unchecked[key] = watch.before
        details = reply.setdefault("details", {})
        statement = details.pop("statement", None)
        if statement and step.marks:
            details["kept"] = step.kept
            details["state"] = _script.outcome(statement[0], statement[1], step.kept, not step.breaks)
        else:
            details["kept"] = False
            if statement:
                details["state"] = "The whole script was rolled back."
        if step.close_error or step.unrecorded:
            details["state"] = "Not everything the failing statement did could be undone; look at the scene before going on."
            details["rollback_error"] = step.close_error or f"Only part of the script was rolled back: {step.unrecorded}."
        if step.breaks:
            details["committed_steps"] = (
                f"{step.breaks} import, merge, undo, reset or fetch in the script closed its undo step there")
    elif reply.get("rolled_back") and step.committed:
        reply["rolled_back"] = "partly"
        reply.setdefault("warnings", []).append(
            "What ran before the script's import, merge, undo, reset or fetch stays in the scene: that closed the "
            "undo step. What came after is gone, with everything the file brought in.")
    elif reply.get("rolled_back") and (step.close_error or step.unrecorded):
        reply["rolled_back"] = "partly"
        reply.setdefault("warnings", []).append(
            f"Not everything could be undone, look at the scene: {step.close_error or step.unrecorded}.")
    elif step.unrecorded:
        reply.setdefault("warnings", []).append(f"Only part of the script can be undone: {step.unrecorded}.")
    elif step.legacy:
        reply.setdefault("warnings", []).append(
            "This 3ds Max bridge predates script undo steps: raw rt and sdk edits are not undoable and survive "
            "a failed script; update the 3dsmax-mcp plugin.")
    selfcheck.settle(sdk, begin, (start for other, start in _unchecked.items() if other != key))
    others = turn.lines()
    if others:
        reply["others"] = others
    return reply


def _missing_packages(site: str) -> str:
    """Why the tool layer cannot load on this 3ds Max's Python, or "" when it can.

    `site` is where the launcher put the packages for this Python: the server's own
    when Max runs the server's Python, else maxmcp/inmax/site/cp<version>.
    """
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    try:
        import pydantic

        if sys.version_info < (3, 10):
            import eval_type_backport  # noqa: F401 - pydantic reads `X | None` annotations with it
    except ImportError as exc:
        return (f"3ds Max runs Python {version}, and the packages the tool layer needs on it did not load "
                f"from {site} ({exc}). Reinstall 3dsmax-mcp; from a source checkout run "
                "`uv run python scripts/release/vendor_inmax.py`")
    if not pydantic.VERSION.startswith("2."):
        return (f"this 3ds Max's own Python has pydantic {pydantic.VERSION} installed, ahead of the pydantic 2 "
                "the tool layer needs")
    return ""


def launch(code: str, timeout_s: float, site: str = "", session: str = "", agent: str = "") -> None:
    """Entry point for run_python's MAXScript launcher; the reply goes to MCP_RunPython_Result."""
    import pymxs

    began = time.time()
    missing = _missing_packages(site)
    if missing:
        reply: dict[str, Any] = {"unavailable": missing}
    elif not binding.available():
        reply = {"unavailable": "this 3ds Max's MCP bridge has no in-process entry point; update the plugin"}
    else:
        try:
            reply = run_script(code, timeout_s, session=session, agent=agent)
        except BaseException as exc:  # noqa: BLE001 - the launcher must always answer
            # BaseException: past here an exception lands in pymxs, whose error printer ends
            # 3ds Max with exit() on a SystemExit.
            reply = {"status": "error", "error": f"{type(exc).__name__}: {exc}", "ran_in": "max"}
    reply["began"] = began  # the caller knows when it sent the script, and so how long that waited
    pymxs.runtime.MCP_RunPython_Result = json.dumps(reply, ensure_ascii=True, default=repr)
