"""The 3dsmax-mcp MCP server.

Every tool is a Python function in maxmcp/tools, declared with @mcp.tool() and called
from scripts as mx.tools.<name>(**arguments). MCP clients list five of them: run_python,
which runs a script against the mx API, and the four that choose which 3ds Max the server
talks to.
"""

import logging
import os
import sys
import threading
import time
from functools import lru_cache, wraps
from importlib import import_module, invalidate_caches
from pathlib import Path
from typing import Any, Callable

import anyio
from mcp.server.lowlevel import NotificationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.stdio import stdio_server
from mcp.server.subscriptions import ToolsListChanged
from mcp.types import ToolAnnotations

from .core.max_client import MaxClient
from .core.tool_response import make_structured_tool
from .registry import ToolRegistry

logging.basicConfig(level=logging.INFO, format="%(message)s")

# The modules of maxmcp/tools whose tools MCP clients list. A client sends its whole tool list to the model
# with every request, so scripts reach the rest.
ROUTING_MODULE = "system.routing"
SCRIPT_MODULE = "system.python_api"
INSTRUCTIONS = (
    "Work in 3ds Max by writing run_python scripts against the mx API; it is the only operational tool. "
    "mx.tools.<name>(**arguments) runs any of the ~180 3dsmax-mcp tools. mx.help() lists them by group, "
    "mx.find_tools('what you need') searches them, and mx.help(name) prints one tool's manual."
)

mcp = MCPServer("3dsmax-mcp", instructions=INSTRUCTIONS)
client = MaxClient()
# Every tool function by name, for mx. run_python itself is not callable from a script.
registry = ToolRegistry(client, skip=("python_api",))
# The calls under way: a request until it is answered, a tool until its thread returns, cancelled or not.
_running: set[Any] = set()

if __name__ == "__main__" and __spec__ is not None:
    sys.modules.setdefault(__spec__.name, sys.modules[__name__])


def _in_worker_thread(tool: Callable[..., Any]) -> Callable[..., Any]:
    """The tool as a coroutine that runs it in a worker thread, abandoned when the call is cancelled.

    Off the event loop, a call waiting on a blocked 3ds Max leaves the server reading, so a
    later call gets the bridge's own busy or not-responding reply instead of a timeout. A
    call still runs start to finish on one thread, as its thread-local state (target,
    transport, script run) requires.

    The SDK runs a plain function on a worker thread too, but waits for it through a cancel,
    so a cancelled call would hold its handler until Max answered. Here the handler ends at
    once; the SDK sends no reply for a cancelled call. The thread runs on until Max answers,
    keeping the pipe, so later calls wait or are told Max is busy. A call still waiting its own
    turn then is not sent: nobody is left to hear what it did.
    """

    @wraps(tool)
    async def run(*args: Any, **kwargs: Any) -> Any:
        gone = threading.Event()

        def call() -> Any:
            _running.add(gone)
            try:
                client.caller_gone(gone)
                return tool(*args, **kwargs)
            finally:
                _running.discard(gone)

        try:
            return await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
        finally:
            gone.set()

    return run


def _install_tool_decorator() -> None:
    """Make @mcp.tool() add a function to the registry, and list it for MCP clients if it is one of theirs."""
    list_tool = mcp.tool

    def register(fn: Any, name: str | None = None) -> Any:
        registry.add(fn, name)
        module = fn.__module__.partition(".tools.")[2]
        if module in (ROUTING_MODULE, SCRIPT_MODULE):
            wrapped = make_structured_tool(
                fn,
                before_call=client.clear_last_response,
                transport_provider=client.get_last_transport,
                # The routing tools pick the target, so they take no expected_pid.
                pid_guard=module != ROUTING_MODULE,
                # A script's renders and captures come back as images beside its reply.
                show_images=module == SCRIPT_MODULE,
            )
            reads = (name or fn.__name__).startswith(("list_", "get_"))
            list_tool(name=name, annotations=ToolAnnotations(readOnlyHint=True) if reads else None)(
                _in_worker_thread(wrapped))
        return fn

    def tool(*args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return register(args[0])
        return lambda fn: register(fn, kwargs.get("name"))

    mcp.tool = tool  # type: ignore[method-assign]


def _source_files() -> dict[str, tuple[int, int]]:
    """Each Python file of the package with the time it was written and its size."""
    found = {}
    for folder, folders, files in os.walk(Path(__file__).resolve().parent):
        # What run_python's launcher leaves out inside 3ds Max too: binaries and the per-Python package copies.
        folders[:] = [name for name in folders if name not in ("site", "native", "__pycache__")]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                try:
                    stat = os.stat(path)
                except OSError:  # an update is replacing it
                    continue
                found[path] = stat.st_mtime_ns, stat.st_size
    return found


# Read before the tools are imported, so that a file written meanwhile counts as changed.
_loaded_source = _source_files()
_install_tool_decorator()
for _module in (ROUTING_MODULE, SCRIPT_MODULE):
    import_module(f".tools.{_module}", package=__package__)
# Its @mcp.resource() entries (plugin manifests and guides) exist once it is imported.
import_module(".tools.inspection.plugins", package=__package__)


SKILL_RESOURCE_URI = "resource://3dsmax-mcp/skill"


def _find_skill_file() -> Path:
    """Locate SKILL.md: bundled inside the package in a wheel, repo root in a checkout."""
    pkg = Path(__file__).resolve().parent
    relative = Path("skills") / "3dsmax-mcp-dev" / "SKILL.md"
    for base in (pkg, pkg.parent):
        candidate = base / relative
        if candidate.is_file():
            return candidate
    return pkg.parent / relative


SKILL_FILE = _find_skill_file()


@lru_cache(maxsize=1)
def _read_skill_file() -> str:
    """Read the local skill guide once and cache it for prompt/resource calls."""
    try:
        return SKILL_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        logging.warning("Skill file not found: %s", SKILL_FILE)
        return "Skill file not found."
    except OSError as exc:
        logging.warning("Could not read skill file %s: %s", SKILL_FILE, exc)
        return "Skill file could not be loaded."


@mcp.resource(SKILL_RESOURCE_URI)
def get_skill() -> str:
    """3ds Max MCP development guide exposed as an MCP resource."""
    return _read_skill_file()


@mcp.prompt()
def max_assistant() -> str:
    """Default assistant instructions for MCP clients like Claude Desktop."""
    return (
        "You are a 3ds Max assistant connected via MCP.\n"
        f"{INSTRUCTIONS}\n"
        "The tool names in the rules below are not top-level MCP tools: call each one inside a run_python "
        "script as mx.tools.<name>(**arguments).\n"
        "Do not inspect repository source files, run Python imports, or run repository tests for live scene requests unless the user explicitly asks for repo/debug/test work or run_python is unavailable.\n"
        "Do not call get_bridge_status or get_session_context as a session preamble or before every task.\n"
        "Use get_bridge_status only when a call fails with a connection/transport error and you need to diagnose the bridge.\n"
        "Use query_scene(action=overview|filter|class|property|selection|delta) for scene reads.\n"
        "Use get_session_context only when the user explicitly wants bridge + capabilities + scene + selection in one call.\n"
        "Use inspect_track_view to browse an object's animation/controller hierarchy before targeting a specific param_path.\n"
        "When working with plugins or unfamiliar classes, use discover_plugin_surface or get_plugin_manifest.\n"
        "Use inspect_plugin_class before making assumptions about a plugin class surface.\n"
        "Use inspect_plugin_instance for live plugin objects when generic object inspection is too shallow.\n"
        "Plugin resources are available under resource://3dsmax-mcp/plugins/{plugin_name}/manifest, /guide, /recipes, and /gotchas.\n"
        "For tyFlow maintenance, inspect with get_tyflow_info first; enable include_flow_properties/include_event_properties/include_operator_properties for deep readback before edits.\n"
        "For tyFlow creation/mutation, use create_tyflow, modify_tyflow_operator, set_tyflow_shape, set_tyflow_physx, and get_tyflow_particles.\n"
        "For RailClone 7.3.5+, read get_railclone_style, replace XML with set_railclone_style using expected_style, then verify get_railclone_output.\n"
        "For Max Creation Graph work, use mcg_search_operators for typed ports, mcg_create_graph for a temp template fork, and mcg_apply_patch for the normal checkpoint-patch-compile-verify-rollback loop.\n"
        "MCG mutations use opaque graph_id values and expected hashes; never ask the user to copy, compile, run, or install a generated graph manually. Keep retries bounded to eight iterations and do not call mcg_reload_operators in the normal per-graph loop.\n"
        "Prefer dedicated tools over raw MAXScript when available.\n"
        "Inspect objects/properties before edits when you do not already have the needed data.\n"
        "After any meaningful mutation, verify with query_scene(action=delta, unchanged_since=<sceneSeq from before>) or re-inspect.\n"
        "Work in natural language with the user, but keep scripts explicit about what they read and change.\n"
        "DO NOT render or start an interactive preview unless the user asks.\n"
        "Open agent_viewport before captures (capture_viewport / capture_multi_view) so you never move the user's view.\n"
        "run_python replies are structured objects: `{ok, result}` on success, `{ok, error}` on failure. A tool call that fails inside a script raises mx.MaxToolError (.code, .message, .hint) and ends the script unless the script catches it. Set MCP_TRIPBACK_MODE=full for elapsed_ms and full transport metadata.\n"
        "If ok is false, read error.message and error.details (script line, tool, code, hint) before retrying or choosing a fallback.\n"
        f"Reference resource: {SKILL_RESOURCE_URI}\n"
        "Load the reference resource only when you need detailed project rules or MAXScript examples.\n"
    )


# What modules remember between calls, for the code that replaces them in a running server.
_KEPT = {
    "core.jobs": ("_jobs",),
    "tools.system.python_api": ("_SESSION", "_namespaces", "_unsent"),
    "tools.scene._query_scene_core": ("_previous_snapshot",),
    "tools.mcg.mcg": ("_WORKSPACE_TEMP", "_GRAPHS", "_PATH_TO_GRAPH", "_SOURCES", "_CHECKPOINTS", "_USED_IDENTIFIERS"),
    "tools.cosmos._cosmos": ("_download_jobs",),
    "tools.rendering._textures": ("_read", "_told"),
}


def _take_over(loaded: dict[str, Any]) -> None:
    """Go on from the maxmcp modules this one replaces: the chosen 3ds Max, the calls waiting in it, and _KEPT."""
    global _running
    before = loaded[f"{__package__}.server"]
    _running = before._running
    # The client's private attributes are its state; the public ones are settings, which this code brings itself.
    vars(client).update({name: value for name, value in vars(before.client).items() if name.startswith("_")})
    for module, names in _KEPT.items():
        name = f"{__package__}.{module}"
        kept = {key: value for key in names if (value := getattr(loaded.get(name), key, None))}
        if kept:
            vars(import_module(name)).update(kept)


class _CurrentSource:
    """Middleware that has a running server answer from the package's current source.

    An MCP client can keep one server for days, through an update of the package. When the source changed, the
    next request that finds no call under way imports maxmcp anew and hands this connection to the new module's
    `mcp`, and the client is told to list the tools again. A call ends on the code it began with. Source that does
    not import (a file saved halfway, an update half done) leaves the loaded code answering until it changes again.
    """

    METHODS = ("server/discover", "tools/list", "tools/call", "prompts/list", "prompts/get",
               "resources/list", "resources/templates/list", "resources/read")
    LOOK_EVERY_S = 1.0

    def __init__(self) -> None:
        self._source = _loaded_source
        self._looked = float("-inf")

    async def __call__(self, ctx: Any, call_next: Callable[[Any], Any]) -> Any:
        if ctx.method not in self.METHODS:
            return await call_next(ctx)
        if self._changed() and self._import_anew():
            # A client on the 2026-07-28 protocol hears it on the stream it subscribed with, any other directly.
            await ctx.session.send_tool_list_changed()
            await mcp._subscriptions.publish(ToolsListChanged())
        request = object()
        _running.add(request)
        try:
            return await call_next(ctx)
        finally:
            _running.discard(request)

    def _changed(self) -> bool:
        now = time.monotonic()
        if _running or now - self._looked < self.LOOK_EVERY_S:
            return False
        self._looked = now
        before, self._source = self._source, _source_files()
        return self._source != before

    def _import_anew(self) -> bool:
        """Serve newly imported code, or go on with the loaded code when the source does not import."""
        def forget() -> dict[str, Any]:
            names = [name for name in sys.modules if name.partition(".")[0] == __package__]
            return {name: sys.modules.pop(name) for name in names}

        loaded = forget()
        invalidate_caches()
        try:
            server = import_module(f"{__package__}.server")
            if "run_python" not in server.registry.functions:  # half a file can still be valid Python
                raise ImportError("the changed source has no run_python")
            server._take_over(loaded)
            handlers = {method: server.mcp._lowlevel_server.get_request_handler(method) for method in self.METHODS}
        except Exception:  # noqa: BLE001 - whatever is wrong with the new source, the old code still works
            forget()
            sys.modules.update(loaded)
            logging.warning("The changed 3dsmax-mcp source does not import; the code loaded before goes on.",
                            exc_info=True)
            return False
        for method, entry in handlers.items():
            mcp._lowlevel_server.add_request_handler(method, entry.params_type, entry.handler)
        loaded.clear()  # pydantic keeps the frames of the import it ran in, and with this one all the old code
        logging.info("3dsmax-mcp source changed: serving the new code.")
        return True


async def _serve() -> None:
    """mcp.run(transport="stdio"), following the source and announcing that the tool list can change."""
    server = mcp._lowlevel_server
    server.middleware.append(_CurrentSource())
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream,
                         server.create_initialization_options(NotificationOptions(tools_changed=True)))


def main():
    from .core.parent_watchdog import start_parent_watchdog

    start_parent_watchdog()
    anyio.run(_serve)
    # Client closed stdin: exit even if non-daemon threads linger, but never
    # while a diagnostics capture holds a Max thread suspended.
    try:
        from .core.suspend_guard import release_all

        release_all()
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass
    finally:
        os._exit(0)


if __name__ == "__main__":
    main()
