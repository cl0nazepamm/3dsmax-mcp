"""The macroScripts 3ds Max saved in each user profile: what install.py and the Windows setup clear.

3ds Max compiles every macroScript it evaluates into
%LOCALAPPDATA%\\Autodesk\\3dsMax\\<year> - 64bit\\<language>\\usermacros\\<category>-<name>.mcr and
loads those files at startup, before any startup script. A file left by an earlier version keeps
its action in Customize User Interface, beside the current one when the macro was only moved
to another category. Both installers delete these before 3ds Max starts again, so an update
shows one entry per action from its first session.
"""
from __future__ import annotations

import os
from pathlib import Path

# Exact names only: other tools share both categories.
RETIRED_USER_MACROS = (
    "MCP-MCP_ToolSmokeTest.mcr",
    "MCP-MCP_Claim_This_Max.mcr",
    "MCP-MCP_Start.mcr",
    "MCP-MCP_Stop.mcr",
    "MCP-MCP_About.mcr",  # moved to CloneTools-MCP_About.mcr
)


def prune_retired_user_macros(local_app_data: Path | None = None) -> list[Path]:
    """Delete the retired .mcr files from every 3ds Max profile; return the ones removed."""
    local = local_app_data or Path(os.environ.get("LOCALAPPDATA", ""))
    profiles = local / "Autodesk" / "3dsMax"
    if not profiles.is_dir():
        return []
    removed: list[Path] = []
    for name in RETIRED_USER_MACROS:
        for macro in profiles.glob(f"*/*/usermacros/{name}"):
            try:
                macro.unlink(missing_ok=True)
                removed.append(macro)
            except OSError:
                pass
    return removed
