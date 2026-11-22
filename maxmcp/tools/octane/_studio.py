"""Drive a running Octane Standalone / Studio through Otoy's MCP endpoint.

Adapted from PowerOCS (powerocs/studio.py, commit a712e81).

Octane 2027.1 serves one tool, octane_lua, at http://localhost:8180/mcp. Each
call runs a Lua script in a fresh Lua state inside the running application, so
the open project is the only thing that carries over between calls.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterator, Optional, Sequence

from ._lua_jobs import CHECK, LOAD, RENDER_FRAME, STATUS
from ._lua_jobs import fields as _fields

DEFAULT_URL = "http://localhost:8180/mcp"


class StudioError(RuntimeError):
    pass


class Studio:
    def __init__(self, url: str = DEFAULT_URL) -> None:
        self.url = url or DEFAULT_URL
        self._id = 0

    def lua_raw(
        self,
        script: str,
        args: Sequence[Any] = (),
        timeout: int = 60,
        max_bytes: int = 65536,
    ) -> dict[str, Any]:
        """Run a Lua script in Octane and return the full structured response dict."""
        self._id += 1
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._id,
            "method": "tools/call",
            "params": {
                "name": "octane_lua",
                "arguments": {
                    "script": script,
                    "args": [str(a) for a in args],
                    "timeoutSeconds": int(timeout),
                    "maxResultBytes": int(max_bytes),
                },
            },
        }).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=int(timeout) + 15) as response:
                payload = json.load(response)
        except (urllib.error.URLError, OSError) as exc:
            raise StudioError(f"no answer from Octane at {self.url}: {exc}") from exc
        if "error" in payload:
            err = payload["error"]
            raise StudioError(str(err.get("message", err) if isinstance(err, dict) else err))
        result = payload["result"]
        text = "".join(c.get("text", "") for c in result.get("content", []))
        if result.get("isError"):
            raise StudioError(text)
        data = result.get("structuredContent") or json.loads(text)
        return dict(data) if isinstance(data, dict) else {"output": str(data)}

    def lua(
        self,
        script: str,
        args: Sequence[Any] = (),
        timeout: int = 60,
        max_bytes: int = 65536,
    ) -> str:
        """Run a Lua script in Octane and return what it printed."""
        return str(self.lua_raw(script, args=args, timeout=timeout, max_bytes=max_bytes).get("output", ""))

    def status(self, timeout: int = 15) -> dict[str, Any]:
        """The open project: version, path, item count, time span, render target, devices."""
        return _fields(self.lua(STATUS, timeout=timeout))

    def load(self, path: str, replace: bool = False) -> dict[str, Any]:
        """Open a project. Refuses to replace a different, non-empty project unless replace is True."""
        info = _fields(self.lua(LOAD, [path.replace("\\", "/"), "1" if replace else "0"], timeout=600))
        if "refused" in info:
            raise StudioError(str(info["refused"]) + "; pass discard=True to replace it")
        if info.get("loaded") != "true":
            raise StudioError(f"Octane could not load {path}")
        return info

    def check(self, path: str) -> dict[str, Any]:
        """Have Octane read a file without opening it as the project."""
        return _fields(self.lua(CHECK, [path.replace("\\", "/")], timeout=600))

    def set_realtime(self, on: bool) -> None:
        self.lua(f"octane.render.setRealTime({'true' if on else 'false'})")

    def render(
        self,
        out_dir: str,
        frames: Sequence[int],
        fps: float,
        start_frame: float = 0.0,
        size: Optional[tuple[int, int]] = None,
        samples: int = 256,
        max_seconds: int = 300,
        prefix: str = "frame",
        image_format: str = "png8",
    ) -> Iterator[tuple[int, str, float]]:
        """Render the open project's frames to image files, one Lua call per frame.

        Switches real-time mode off first. Yields (frame, path, seconds) per saved frame.
        """
        ext = "exr" if image_format.startswith("exr") else "png"
        w, h = size or (0, 0)
        for frame in frames:
            out_path = f"{out_dir.replace(chr(92), '/')}/{prefix}_{int(frame):04d}.{ext}"
            info = _fields(self.lua(
                "octane.file.createDirectory(arg[8])\n" + RENDER_FRAME,
                [
                    out_path,
                    (frame - start_frame) / fps,
                    samples,
                    max_seconds,
                    w,
                    h,
                    image_format,
                    out_dir.replace("\\", "/"),
                ],
                timeout=min(600, max_seconds + 60),
            ))
            if "error" in info or info.get("saved") != "true":
                raise StudioError(f"frame {frame}: {info.get('error', 'image was not saved')}")
            yield frame, out_path, float(info["seconds"])
