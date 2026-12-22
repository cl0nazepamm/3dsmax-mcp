"""The user's mcp_config.ini, as the server reads it."""
from __future__ import annotations

import configparser
import os
from pathlib import Path

# The longest side, in pixels, of an image a reply shows the model: (default, least, most). An
# image costs the model tokens by its area.
IMAGE_MAX_EDGE = (1280, 256, 4096)


def _configured_text(key: str) -> str | None:
    """`[mcp] <key>` from %LOCALAPPDATA%\\3dsmax-mcp\\mcp_config.ini, lowercase; None without one."""
    local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_appdata:
        return None
    parser = configparser.ConfigParser()
    try:
        parser.read(Path(local_appdata) / "3dsmax-mcp" / "mcp_config.ini", encoding="utf-8")
        return parser.get("mcp", key, fallback="").strip().lower() or None
    except (OSError, configparser.Error):
        return None


def image_max_edge() -> int:
    """`image_max_edge`: MCP_IMAGE_MAX_EDGE (or THREEDSMAX_MCP_IMAGE_MAX_EDGE), else the installed config value, else the default.

    Kept inside its bounds; what is not a whole number counts as not set.
    """
    default, least, most = IMAGE_MAX_EDGE
    for text in (os.environ.get("MCP_IMAGE_MAX_EDGE"), os.environ.get("THREEDSMAX_MCP_IMAGE_MAX_EDGE"),
                 _configured_text("image_max_edge")):
        try:
            return min(most, max(least, int(text or "")))
        except ValueError:
            continue
    return default
