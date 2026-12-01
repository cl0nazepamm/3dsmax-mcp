"""mx.octane: thin shorthands for the Octane Standalone bridge tools."""

from __future__ import annotations

from typing import Any, Optional, Sequence

from ._runtime import call

__all__ = ["octane"]


def _frames(frames: Any) -> Any:
    """A frame spec as it travels to the tool. A (start, end, step) tuple goes as the range dict:
    as a list of three it would read as three explicit frames."""
    if isinstance(frames, tuple):
        if len(frames) == 3:
            return {"start": frames[0], "end": frames[1], "step": frames[2]}
        return list(frames)
    return frames


def status(
    target: str = "studio",
    *,
    url: Optional[str] = None,
    queue: Optional[str] = None,
    start: bool = False,
    stop: bool = False,
) -> dict[str, Any]:
    """Inspect Octane Studio or headless Octane status (endpoint, open project, running job).

    On target="headless", start=True starts the job server and stop=True ends it (freeing its
    GPU and licence; it otherwise idles out after 30 minutes).
    """
    return call("octane_status", target=target, url=url, queue=queue, start=start, stop=stop)


def lua(
    script: str,
    args: Sequence[Any] = (),
    *,
    target: str = "studio",
    timeout: int = 60,
    max_bytes: int = 65536,
    url: Optional[str] = None,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Run a raw Octane Lua script on Studio or headless Octane."""
    return call(
        "octane_lua",
        script=script,
        args=[str(a) for a in args] if args else None,
        target=target,
        timeout=timeout,
        max_bytes=max_bytes,
        url=url,
        queue=queue,
    )


def send(
    method: str = "orbx",
    target: str = "studio",
    into: str = "new",
    discard: bool = False,
    parts: Optional[Sequence[str]] = None,
    frames: Any = None,
    path: Optional[str] = None,
    *,
    nodes: Any = None,
    layers: Any = None,
    name: Optional[str] = None,
    reference: Optional[bool] = None,
    include_children: bool = True,
    include_lights: Optional[bool] = None,
    close_ipr: bool = True,
    link: Any = None,
    overwrite: bool = False,
    url: Optional[str] = None,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Export the 3ds Max scene (or selected nodes/layers) and load/append it in Octane Standalone.

    ORBX to Studio defaults to `reference=True`: opens a clean .ocs workspace with a GT_REFERENCE node
    so you are never trapped inside the .orbx, can append multiple ORBX exports side by side, and
    re-sending via `link=` swaps only that reference node in place.
    """
    frames_arg = _frames(frames)
    nodes_arg = list(nodes) if isinstance(nodes, tuple) else nodes
    if isinstance(nodes_arg, list):
        nodes_arg = [int(n.handle) if hasattr(n, "handle") else n for n in nodes_arg]
    elif hasattr(nodes_arg, "handle"):
        nodes_arg = [int(nodes_arg.handle)]
    layers_arg = list(layers) if isinstance(layers, tuple) else layers
    return call(
        "octane_send",
        method=method,
        target=target,
        into=into,
        discard=discard,
        parts=list(parts) if parts is not None else None,
        frames=frames_arg,
        path=path,
        nodes=nodes_arg,
        layers=layers_arg,
        name=name,
        reference=reference,
        include_children=include_children,
        include_lights=include_lights,
        close_ipr=close_ipr,
        link=link,
        overwrite=overwrite,
        url=url,
        queue=queue,
    )


def sync(
    link: Any,
    apply: bool = False,
    *,
    remove: bool = False,
    close_ipr: bool = True,
) -> dict[str, Any]:
    """OCS links only: preview (apply=False) or apply Max changes into Octane, reporting conflicts."""
    return call("octane_sync", link=link, apply=apply, remove=remove, close_ipr=close_ipr)


def compare(
    link: Any,
    other: Optional[str] = None,
) -> dict[str, Any]:
    """Compare live 3ds Max vs Octane (materials, lights, camera, render target), or two .ocs exports."""
    return call("octane_compare", link=link, other=other)


def render(
    link: Any,
    frames: Any = None,
    samples: int = 512,
    size: Optional[Sequence[int]] = None,
    out_dir: Optional[str] = None,
    image_format: str = "png8",
    wait: float = 0.0,
    allow_concurrent: bool = False,
    *,
    target: Optional[str] = None,
    max_seconds: int = 300,
    prefix: Optional[str] = None,
    gpus: Optional[Sequence[int]] = None,
) -> dict[str, Any]:
    """Render frames from a sent link in Octane (checks GPU + Max Octane viewport first).

    frames: one frame, (start, end), (start, end, step), or a list of three or more exact frames.
    """
    frames_arg = _frames(frames)
    size_arg = [int(size[0]), int(size[1])] if size is not None else None
    return call(
        "octane_render",
        link=link,
        frames=frames_arg,
        samples=samples,
        size=size_arg,
        out_dir=out_dir,
        image_format=image_format,
        wait=wait,
        allow_concurrent=allow_concurrent,
        target=target,
        max_seconds=max_seconds,
        prefix=prefix,
        gpus=[int(g) for g in gpus] if gpus is not None else None,
    )


def job(
    job_id: str,
    wait: float = 0.0,
    *,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Check progress or collect the result of a headless Octane job."""
    return call("octane_job", job_id=job_id, wait=wait, queue=queue)


def cancel(
    job_id: Optional[str] = None,
    *,
    queue: Optional[str] = None,
) -> dict[str, Any]:
    """Cancel a queued or running headless Octane job (default: currently running job)."""
    return call("octane_cancel", job_id=job_id, queue=queue)


class _Octane:
    """Octane Standalone bridge namespace (`mx.octane`)."""

    status = staticmethod(status)
    lua = staticmethod(lua)
    send = staticmethod(send)
    sync = staticmethod(sync)
    compare = staticmethod(compare)
    render = staticmethod(render)
    job = staticmethod(job)
    cancel = staticmethod(cancel)


octane = _Octane()
