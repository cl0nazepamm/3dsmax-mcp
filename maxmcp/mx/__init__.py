"""mx: a Python API for 3ds Max over the guarded 3dsmax-mcp tools.

    import maxmcp.mx as mx
    block = mx.box("Block", width=100, length=60, height=40, pos=(900, 0, 0))
    print(block.bbox)

Hand-made helpers live in the domain modules (objects, placing, modeling, shading, view,
files) and are re-exported here. Every tool is also callable by its own name, as
mx.<name>(**arguments) or mx.tools.<name>(**arguments); a helper of that name comes first.
mx.help() lists the tools by group, mx.find_tools("words") searches them, mx.help(name)
returns one tool's manual and mx.maxscript(code) runs raw MAXScript.

Inside 3ds Max, run_python also sets mx.sdk (and `sdk` in the script): the _mx scene
object model bound from the 3ds Max SDK. mx.help("sdk") documents it. There the helpers
return sdk nodes; outside 3ds Max they return mx.Node, which offers the same core members
under the same names (mx/_node.py).
"""

from __future__ import annotations

from importlib import import_module
from inspect import isfunction
from typing import Any

from ._natural import taking
from ._node import Box, Node, Point3
from ._runtime import (MaxToolError, call, find_tools, help, maxscript, ms_value, node_handle, node_name,
                       rollback, set_backend, show, suggest, tools)

_DOMAINS = ("objects", "placing", "modeling", "shading", "view", "files", "octane")
_CORE = ["Box", "MaxToolError", "Node", "Point3", "call", "find_tools", "help", "maxscript", "ms_value",
         "node_handle", "node_name", "rollback", "set_backend", "show", "tools"]


def __getattr__(name: str) -> Any:
    # Domain helpers load on first use, so one domain module never blocks another.
    for domain in _DOMAINS:
        module = import_module(f".{domain}", __name__)
        if name in getattr(module, "__all__", ()):
            helper = getattr(module, name)
            return taking(helper) if isfunction(helper) else helper
    if not name.startswith("_"):
        if name in dir(tools):
            return getattr(tools, name)
        raise AttributeError(f"mx has no {name!r}.{suggest(name)} mx.find_tools({name.replace('_', ' ')!r}) searches "
                             "helpers, tools and sdk.")
    raise AttributeError(f"module 'mx' has no attribute {name!r}")


def helper_names() -> list[str]:
    """The names mx itself offers, the tools it passes on left out."""
    names = list(_CORE)
    for domain in _DOMAINS:
        names += list(getattr(import_module(f".{domain}", __name__), "__all__", ()))
    return sorted(set(names))


def __dir__() -> list[str]:
    return helper_names()
