"""run_python: one script against the mx API instead of many tool calls.

The script runs inside 3ds Max when it can: mx calls reach the native bridge in-process,
pymxs is in scope and the script is one undo step, a failing line undone alone. Otherwise (an older bridge, or a
Max whose Python differs from the server's) it runs here, in the MCP server, with imports
limited to mx and the standard library's math/json/re family, each tool call its own undo step.

A script that only reads manuals (mx.help, mx.find_tools) needs no 3ds Max: it is answered here at once, with the
text it would get there, however long 3ds Max is busy.
"""

from __future__ import annotations

import ast
import builtins
import json
import pickle
import sys
import sysconfig
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import uuid4

from ...assets import ASSETS
from ...server import client, mcp
from ... import mx
from ...core.maxscript import safe_string
from ...core.max_client import DialogBlocked, MaxBridgeError, MaxBusyError, RequestOutcomeUnknown
from ...mx import _runtime, _script

_MODULES = frozenset({
    "math", "cmath", "json", "re", "itertools", "functools", "collections", "statistics", "random",
    "dataclasses", "typing", "enum", "copy", "string", "decimal", "fractions", "operator", "textwrap", "numbers",
})
_BUILTINS = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytes", "callable", "chr", "classmethod", "complex", "dict",
    "dir", "divmod", "enumerate", "filter", "float", "format", "frozenset", "getattr", "hasattr", "hash", "hex",
    "id", "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min", "next", "object", "oct",
    "ord", "pow", "property", "range", "repr", "reversed", "round", "set", "setattr", "slice", "sorted",
    "staticmethod", "str", "sum", "super", "tuple", "type", "zip", "__build_class__",
    "ArithmeticError", "AssertionError", "AttributeError", "Exception", "IndexError", "KeyError", "LookupError",
    "NotImplementedError", "RuntimeError", "StopIteration", "TimeoutError", "TypeError", "ValueError",
    "ZeroDivisionError",
)


def _import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    if name in {"mx", "maxmcp.mx"}:
        return sys.modules["maxmcp.mx"]  # the current one: variables outlive a reload of this module
    if level == 0 and name.split(".")[0] in _MODULES:
        return builtins.__import__(name, globals, locals, fromlist, level)
    raise ImportError(f"{name!r} is not available here; use mx, or one of: {', '.join(sorted(_MODULES))}")


# An agent's scripts share one set of variables: inside 3ds Max under this server process's key and the agent's name,
# here in _namespaces.
_SESSION = uuid4().hex
_namespaces: dict[str, dict[str, Any]] = {}
# The scripts under way: [agent, whether another one ran beside it under the same name]. The subagents of a chat
# share its server process, so nothing but the name tells them apart.
_under_way: list[list[Any]] = []
_under_way_lock = threading.Lock()


@contextmanager
def _named(agent: str) -> Iterator[list[Any]]:
    mine = [agent, False]
    with _under_way_lock:
        for other in _under_way:
            if other[0] == agent:
                other[1] = mine[1] = True
        _under_way.append(mine)
    try:
        yield mine
    finally:
        with _under_way_lock:
            _under_way[:] = [entry for entry in _under_way if entry is not mine]


# ── Scripts that only read manuals ───────────────────────────────

_READERS = frozenset({"help", "find_tools"})
_ERRORS = frozenset(name for name in _BUILTINS if name[0].isupper())
# What such a script may use beside mx: names that compute from their arguments and reach nothing else.
_COMPUTING = _ERRORS | {
    "abs", "all", "any", "ascii", "bool", "chr", "dict", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "int", "isinstance", "len", "list", "map", "max", "min", "ord", "print", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "str", "sum", "tuple", "type", "zip",
}
_SYNTAX = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.If, ast.Try, ast.ExceptHandler, ast.Pass, ast.Break,
    ast.Continue, ast.Name, ast.Constant, ast.Attribute, ast.Call, ast.keyword, ast.Starred, ast.Subscript, ast.Slice,
    ast.JoinedStr, ast.FormattedValue, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.comprehension, ast.IfExp, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.expr_context,
    ast.boolop, ast.unaryop, ast.cmpop, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.BitOr,
    ast.BitAnd, ast.BitXor,
)
# The variables such scripts leave, by agent, until its next script takes them into 3ds Max.
_unsent: dict[str, dict[str, Any]] = {}


class _Elsewhere(BaseException):
    """This script is for 3ds Max after all. No `except` that the recognizer lets through catches it."""


class _Computing(dict):
    """The builtins of a script that only reads manuals."""

    def __missing__(self, name: str) -> Any:
        raise _Elsewhere(name)  # not assigned yet here; inside 3ds Max the agent may have a variable of that name


class _Manuals:
    """mx for a script that only reads manuals."""

    def __getattr__(self, name: str) -> Any:
        value = getattr(mx, name)
        if name not in _READERS:
            return value

        def read(*args: Any, **arguments: Any) -> str:
            try:
                return value(*args, **arguments)
            except mx.MaxToolError:  # the manuals' own answer: there is no such page
                raise
            except Exception as exc:
                raise _Elsewhere() from exc

        return read


def _only_reads_manuals(code: str, variables: Any) -> bool:
    """Whether the script does nothing but read manuals and compute with their text. In doubt it does more.

    `variables` are the names that the agent's scripts of this kind left before, which this one may go on with.
    """
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    stored = {node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    stored |= {node.name for node in nodes if isinstance(node, ast.ExceptHandler) and node.name}
    if any(name in {"mx", "sdk", "rt", "pymxs"} or name.startswith("__") or hasattr(builtins, name) for name in stored):
        return False
    known = _COMPUTING | stored | set(variables)
    reads = False
    placed = set()  # each `mx` that stands where it may; ast.walk comes to a call before its parts

    def of_mx(node: Any) -> str:
        return node.attr if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                             and node.value.id == "mx") else ""

    for node in nodes:
        if not isinstance(node, _SYNTAX):
            return False
        if isinstance(node, ast.Call) and of_mx(node.func) in _READERS:
            reads = True
            placed.add(node.func.value)
            for given in node.args if node.func.attr == "help" else ():
                if of_mx(given) and given.attr in _documented():  # mx.help(mx.box)
                    placed.add(given.value)
        elif isinstance(node, ast.ExceptHandler):
            for caught in node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]:
                if of_mx(caught) == "MaxToolError":
                    placed.add(caught.value)
                elif not (isinstance(caught, ast.Name) and caught.id in _ERRORS):
                    return False
        elif isinstance(node, ast.Attribute):
            if not isinstance(node.ctx, ast.Load) or node.attr.startswith("_") and node.attr != "__name__":
                return False
        elif isinstance(node, ast.comprehension) and node.is_async:
            return False
        elif isinstance(node, ast.Name):
            if node.id == "mx" and node in placed:
                continue
            if node.id not in known:
                return False
            reads = reads or node.id in variables
    return reads


def _documented() -> set[str]:
    """What mx.<name> gives in a script inside 3ds Max too."""
    return {*dir(mx), *dir(mx.tools)} - _runtime._ROUTING


def _read_manuals(code: str, timeout_s: float, agent: str) -> dict[str, Any] | None:
    """The reply to a script that only reads manuals, or None for 3ds Max to run it, as if it had not been tried.

    Its variables are kept for the agent's next script. One that cannot be copied sends the script to 3ds Max.
    """
    left = _unsent.get(agent, {})
    if not _only_reads_manuals(code, left):
        return None
    namespace: dict[str, Any] = {"__builtins__": _Computing({name: getattr(builtins, name) for name in _COMPUTING}),
                                 "__name__": "__mx_script__", "mx": _Manuals(), "print": None}
    given = set(namespace)
    namespace.update(pickle.loads(pickle.dumps(left)))
    reply = _script.execute(code, namespace, timeout_s)
    if reply.get("status") == "error":
        if reply.get("code") != "NOT_FOUND":
            return None
        details = reply["details"]
        details["kept"] = False
        details["state"] = _script.outcome(*details.pop("statement"), False)
    try:
        variables = {name: value for name, value in namespace.items() if name not in given}
        copied = pickle.loads(pickle.dumps(variables))
    except Exception:  # noqa: BLE001 - whatever pickle makes of an iterator, a type of the script's own, ...
        return None
    if copied != variables:
        return None
    _unsent.setdefault(agent, {}).update(copied)
    reply["ran_in"] = "server"
    return reply


# ── Scripts that work on the scene ───────────────────────────────


def _run_in_server(code: str, timeout_s: float, agent: str = "", variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Imports limited to mx and the standard math/json/re family: a guard rail, not a security boundary."""
    namespace = _namespaces.setdefault(agent, {})
    if not namespace:
        safe_builtins: dict[str, Any] = {name: getattr(builtins, name) for name in _BUILTINS}
        safe_builtins["__import__"] = _import
        namespace["__builtins__"] = safe_builtins
    namespace.update(variables or {}, __name__="__mx_script__", mx=mx)
    reply = _script.execute(code, namespace, timeout_s)
    if reply.get("status") == "error" and "details" in reply:
        reply["details"].pop("statement", None)
        reply["details"]["state"] = "Tool calls that finished stay in the scene, each as its own undo step."
    reply["ran_in"] = "server"
    return reply


def _bootstrap(code: str, timeout_s: float, agent: str = "", variables: dict[str, Any] | None = None) -> str:
    """Python source that 3ds Max runs: maxmcp.inmax on its path, `variables` among the agent's, then the script.

    Max keeps imported modules for the session, so maxmcp is imported anew when its
    source changed since the last script (a development checkout, or an upgrade).

    The tool layer's packages (pydantic, Pillow) are compiled per Python. A 3ds Max that
    runs the server's Python takes the server's; any other takes the copy built for its
    Python (maxmcp/inmax/site/cp311 and so on), which goes before `root`: installed,
    `root` is the server's own site-packages.
    """
    package = str(ASSETS.parent)
    root = str(ASSETS.parent.parent)
    site = sysconfig.get_paths()["purelib"]
    max_sites = str(ASSETS.parent / "inmax" / "site")
    key = f"{_SESSION}/{agent}" if agent else _SESSION  # as the runner names the agent's variables
    take = (f"import pickle\n_runner._space({key!r}).update(pickle.loads({pickle.dumps(variables, 4)!r}))\n"
            if variables else "")
    return (
        "import os, sys\n"
        f"_same = sys.version_info[:2] == {tuple(sys.version_info[:2])!r}\n"
        f"_site = {site!r} if _same else os.path.join({max_sites!r}, 'cp%d%d' % sys.version_info[:2])\n"
        f"for _path in (({root!r}, _site) if _same else (_site, {root!r})):\n"
        "    if _path not in sys.path: sys.path.append(_path)\n"
        "_stamp = 0\n"
        f"for _d, _ds, _fs in os.walk({package!r}):\n"
        # Packaged binaries and the per-Python package copies are not the tool layer's source.
        "    _ds[:] = [_n for _n in _ds if _n not in ('site', 'native', '__pycache__')]\n"
        "    for _f in _fs:\n"
        "        if _f.endswith('.py'): _stamp = max(_stamp, os.path.getmtime(os.path.join(_d, _f)))\n"
        "if getattr(sys, '_maxmcp_stamp', None) != _stamp:\n"
        "    for _name in [n for n in sys.modules if n == 'maxmcp' or n.startswith('maxmcp.')]:\n"
        "        del sys.modules[_name]\n"
        "    sys._maxmcp_stamp = _stamp\n"
        "import maxmcp.inmax.runner as _runner\n"
        f"{take}"
        f"_runner.launch({code!r}, {float(timeout_s)!r}, _site, {_SESSION!r}, {agent!r})\n"
    )


def _launcher(code: str, timeout_s: float, agent: str = "", variables: dict[str, Any] | None = None) -> str:
    """MAXScript that runs the script through maxmcp.inmax inside Max and returns its JSON reply.

    No hold may be open around the script: the runner opens the script's own undo step
    (script_hold), which refuses while another hold is open. So no `undo on`, and no
    python.Execute either, which runs its code inside a hold of its own; builtins.exec
    called through python.import opens none.
    """
    bootstrap = safe_string(f"exec({ascii(_bootstrap(code, timeout_s, agent, variables))}, {{}})")
    return f'''(
    if theHold.Holding() then
        "{{\\"status\\":\\"error\\",\\"code\\":\\"USER_BUSY\\",\\"error\\":\\"3ds Max has an open undo operation; finish it, then run the script again.\\"}}"
    else (
        global MCP_RunPython_Result
        local previous = MCP_RunPython_Result
        local reply
        MCP_RunPython_Result = undefined
        try (
            local py = python.import "builtins"
            py.exec "{bootstrap}" (py.dict())
            reply = MCP_RunPython_Result
        ) catch (
            MCP_RunPython_Result = previous
            throw()
        )
        MCP_RunPython_Result = previous
        if classof reply != String do throw "run_python returned no result."
        reply
    )
)'''


WAITED_S = 5.0  # a wait for 3ds Max worth telling, so nobody takes it for the script's own time


def _run_in_max(code: str, timeout_s: float, agent: str = "",
                variables: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
    """(reply, "") when the script ran inside Max, else (None, why it could not)."""
    sent = time.time()
    client.doing(f"the script of {agent!r}" if agent else "a script")
    try:
        response = client.send_command(_launcher(code, timeout_s, agent, variables), cmd_type="maxscript",
                                       timeout=timeout_s + 30)
    except MaxBusyError as exc:
        return {"status": "error", "code": exc.code, "error": str(exc), "retryable": True}, ""
    except MaxBridgeError as exc:
        return None, f"3ds Max refused to run Python ({exc})"
    finally:
        client.doing("")
    text = response.get("result")
    try:
        reply = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        return None, f"unexpected reply from 3ds Max: {str(text)[:200]}"
    if "unavailable" in reply:
        return None, str(reply["unavailable"])
    waited = reply.pop("began", sent) - sent
    if waited >= WAITED_S:
        reply["waited"] = f"{waited:.0f} s for its turn, behind other calls or a render"
    return reply, ""


@mcp.tool()
def run_python(code: str, timeout_s: float = 300, where: str = "auto", agent: str = "") -> dict:
    """Run a Python script in 3ds Max. Write it as you would for Blender: build, measure, loop and check in one go.

    In scope: `mx` (makers, edits, checks and every tool), `sdk` (the scene as Python objects, straight from the 3ds
    Max SDK), `rt` (pymxs.runtime) and pymxs. Units are scene units, z is up, degrees everywhere, front looks along +y.

        seat = mx.box("Seat", size=(45, 45, 4), pos=(0, 0, 43), color="#8a5a33")
        leg = mx.cylinder("Leg", radius=2, height=43, pos=(-19, -19, 0), material=seat.material)
        legs = mx.array(leg, (2, 2), (38, 38, 0))
        back = mx.box("Back", size=(45, 3, 45), pos=(0, 21, 47), rot=(-8, 0, 0), parent=seat)
        print(mx.contacts([seat, *legs]).summary)
        mx.capture()

    Variables, imports and functions stay for the next script. When a line fails, that line alone is undone and the
    lines before it stay done; the reply says which line to go on from, so send only the rest. A script is one undo
    step. mx.rollback() at the end drops everything it did, for trying something out. An import, a merge or an undo
    inside the script closes the step before it.

    Make (each returns its node). All take pos (the bottom center, or pos_mode="center"/"pivot"), rot, scale, parent,
    layer, material, color, and any parameter of the class by name:
      mx.box(name, size=(x, y, z)), sphere(radius), cylinder(radius, height), cone(radius1, radius2, height),
      tube(radius1, radius2, height), torus(radius1, radius2), plane(size), text(name, "OPEN", size, extrude), dummy(pos),
      mx.create("ChamferBox", "Seat", size=(40, 40, 6), fillet=1) for any other class
      mx.extrude([(x, y), ...], height), mx.lathe([(radius, z), ...]), mx.sweep(path_points, radius=2) or profile=[...],
      mx.spline(name, points, closed), mx.loft(sections)
      mx.mesh(name, polygons, uvs=100, smooth=30), each polygon a list of points, or mx.mesh(name, vertices, faces) with
      faces counted from 0: whatever you can compute, in one call. uvs=100 maps it at real size, 100 units a repeat.
    Arrange: mx.array(node, 5, (100, 0, 0)), (nx, ny) for a grid, around=center for a ring; mx.mirror(node, "x");
      mx.scatter(rock, ground, 50, scale=(0.5, 1.5)); mx.drop(vase, table) onto its surface;
      mx.align(lamp, table, z="bottom_to_top"); mx.group(nodes, name); mx.clone, parent, select, delete (nodes or lists)
    Edit: mx.boolean(wall, window), or "union" / "intersect"; mx.add_modifier(node, "Bend", angle=30);
      mx.mesh_edit(node, operations) for polygons; mx.uv_map(node, "box", size=50)
    Look: mx.material(nodes, base_color="#cc2222", roughness=0.4, metalness=1) is a PhysicalMaterial; name another
      class, or a material the scene has, second. steel = mx.material(name="Steel", metalness=1) is on no object yet.
      mx.light(name, "rectangle", pos=, target=, intensity=, unit="lm"), and mx.light(name, intensity=) to change it;
      mx.sun(elevation, azimuth), mx.camera(name, pos=, target=, fov=), the same on every renderer;
      mx.render_setup() for the renderer, environment and exposure, and glowing objects (kind "emitter").
    Animate: mx.keyframes(ball, "pos", {0: (0, 0, 0), 30: (0, 0, 50)}); also "rot.z", "scale" or a parameter
    Files: mx.import_file(path), mx.smart_import(path) with materials from its textures, mx.export("chair.glb", nodes)
    Find: mx.find("Wall*", class_name=, layer=), mx.get(name), mx.selection(), mx.scene()
    Check: mx.bbox(nodes), mx.measure(a, b) for the gap, mx.raycast(origin, direction), mx.contacts(nodes) for parts
      through or off each other, mx.qa(node) for open and flipped faces
    See: mx.capture() shows front, right, back and top; mx.capture(node, views=["three_quarter"], shading="clay",
      edges=True) one or several nodes. Captures come back with the reply and never move the user's view.
      mx.show(path) shows a file; mx.show(shot, "photo.jpg") puts a capture or render beside its reference, and
      crop=(left, top, right, bottom) in 0-1 enlarges the same part of both. Look once after each stage of visible
      work. mx.render(camera) only when the user asks for a render: small while tuning, full size once at the end.

    A node: .name .pos .rot .scale .size .parent .children .layer .material .color .hidden .bbox (.min .max .center .size)
      .modifiers .params .move(x, y, z) .rotate(x, y, z) .delete(), and its object's own parameters: node.radius = 12.
      Assign whole values: node.pos = (0, 0, 5) or node.pos += (0, 0, 5). node.position, .location, .rotation and
      .dimensions work too.
    sdk, collections that work alike: sdk.nodes["Ball"], "Ball" in sdk.nodes, for n in sdk.nodes, sdk.nodes("Wall*",
      cls="Box"), sdk.nodes.new("Sphere", "Ball", pos=, radius=10); also .materials .texmaps .layers .selection .groups
      .classes. with sdk.at(10): reads or keys at a frame, with sdk.animate(): keys what is set. sdk.mark() and
      sdk.changes(mark) report what changed in the scene since. mx.help("sdk").
    Parameters of any class or plugin, by name: mx.params(class_name="Bend", kind="modifier") lists them with ranges,
      choices and defaults; mx.params(node, "modifiers[Bend]") reads one's, and a dict third sets it. Colors are
      "#rrggbb" as on screen or 0-1 linear, choices their names, a map slot {"class": "Bitmaptexture",
      "params": {"filename": path}}.

    Every tool is a function too: mx.<tool>(**arguments), or mx.tools.<tool>. mx.find_tools("scatter on a surface")
    searches helpers, tools and sdk; mx.help(name) prints one manual, mx.help() lists all. mx.maxscript(code) runs
    MAXScript. A failed call raises mx.MaxToolError (.code, .message, .hint).

    Several agents on one scene: each passes agent="chairs", its own name, and has its own variables and undo steps.
    Scripts take turns, and 3ds Max answers its user between them, so send short ones. `others` in a reply says what
    you and another agent did to each other's objects; mx.agents() gives each one's objects, to put the parts together.
    All share one AGENT VIEWPORT with one live preview, and a render holds 3ds Max for everyone: leave both to one agent.

    Returned: print() output, `result`, the calls made in one line, warnings, images, and `check`: parts you made or
    moved that touch nothing, go into each other or flicker, each said once. Fix those that are not meant. An edit
    that failed raises or warns, so what a reply reports needs no reading back. `ran_in` is "server" for a script that
    only reads manuals, which never waits for 3ds Max, and when 3ds Max could not run the script itself: then only mx
    is in scope, helpers that need sdk are missing, imports are limited to math, json, re and the like, and each call
    is its own undo step. where="max" or "server" forces one.
    """
    if where not in {"auto", "max", "server"}:
        return {"status": "error", "error": "where must be 'auto', 'max' or 'server'"}
    agent = " ".join(agent.split())[:40]
    with _named(agent) as mine:
        reply = _run(code, timeout_s, where, agent)
    if mine[1]:
        reply.setdefault("warnings", []).append(
            (f"Another script ran at the same time under the name {agent!r}." if agent else
             "Another script ran at the same time without a name.")
            + " Agents that work side by side each pass a name of their own as `agent`, or they share their variables.")
    return reply


def _run(code: str, timeout_s: float, where: str, agent: str) -> dict[str, Any]:
    if where == "server":
        return _run_in_server(code, timeout_s, agent)
    reply = _read_manuals(code, timeout_s, agent) if where == "auto" else None
    if reply is not None:
        return reply
    variables = _unsent.pop(agent, {})
    taken = False
    try:
        reply, reason = _run_in_max(code, timeout_s, agent, variables)
        taken = reply is not None and "ran_in" in reply
    except (DialogBlocked, RequestOutcomeUnknown):  # the script is under way in 3ds Max, or was
        taken = True
        raise
    finally:
        if variables and not taken:
            _unsent[agent] = {**variables, **_unsent.get(agent, {})}
    if reply is not None:
        return reply
    if where == "max":
        return {"status": "error", "error": f"Cannot run inside 3ds Max: {reason}"}
    reply = _run_in_server(code, timeout_s, agent, _unsent.pop(agent, None))
    reply["note"] = f"Ran in the MCP server, not inside 3ds Max: {reason}"
    return reply
