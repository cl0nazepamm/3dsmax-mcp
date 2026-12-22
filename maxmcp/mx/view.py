"""mx view helpers: captures, the AGENT VIEWPORT and set_viewport."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from ._natural import flat, is_node
from ._node import Node
from ._runtime import MaxToolError, _image_path, answers, call, node_name, require_sdk, warn
from ._runtime import show as _show

__all__ = [
    "capture",
    "overlay",
    "capture_viewport",
    "capture_vfb",
    "open_viewport",
    "frame",
    "orbit",
    "zoom",
    "pan",
    "viewport_render",
    "viewport_capture",
    "viewport_stop_capture",
    "pick",
    "viewport_status",
    "release_viewport",
    "look",
]


def _plain(value: Any) -> Any:
    # Tuples (nested too) become lists; a bare string or number passes through for the tool to coerce.
    return [_plain(v) for v in value] if isinstance(value, (list, tuple)) else value


def _names(targets: Node | str | Sequence[Node | str] | None) -> list[str] | None:
    return None if targets is None else [node_name(target) for target in flat([targets])]


def _shown(result: Any, show: bool) -> Any:
    if show:
        _show(result)
    return result


def _checked(crop: Sequence[float] | None) -> Sequence[float] | None:
    if crop is not None and not (len(crop) == 4 and 0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1):
        raise ValueError(f"crop is (left, top, right, bottom) as fractions of the picture, 0-1, not {crop!r}")
    return crop


def _opened(file: Any, crop: Sequence[float] | None = None) -> tuple[Any, tuple[int, int], tuple[int, int, int, int]]:
    """(the picture upright, or the part of it, the whole's size, the part's box in its pixels)."""
    from PIL import Image, ImageOps

    with Image.open(file) as opened:
        part = ImageOps.exif_transpose(opened).convert("RGB")
    width, height = part.size
    box = (0, 0, width, height)
    if crop is not None:
        left, top, right, bottom = crop
        box = (int(left * width), int(top * height), round(right * width), round(bottom * height))
        box = (box[0], box[1], max(box[2], box[0] + 1), max(box[3], box[1] + 1))
        part = part.crop(box)
    return part, (width, height), box


def _new_file(kind: str) -> Path:
    folder = Path(tempfile.gettempdir()) / "3dsmax-mcp"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{kind}_{time.time_ns()}.jpg"


def picture(files: Sequence[Any], crop: Sequence[float] | None = None) -> str:
    """One image file of one or two pictures at one scale, whole or the same part of each (mx.show)."""
    from PIL import Image

    _checked(crop)
    parts = [_opened(file, crop)[0] for file in files]
    # Wide pictures go one above the other, others side by side: each then has the most pixels.
    stacked = parts[0].width > parts[0].height
    side = 0 if stacked else 1
    length = min(max(max(part.size[side] for part in parts), 900), 1400 if stacked else 1000)
    parts = [part.resize((max(1, round(part.width * length / part.size[side])),
                          max(1, round(part.height * length / part.size[side]))), Image.LANCZOS) for part in parts]
    gap = 8
    along = sum(part.size[1 - side] for part in parts) + gap * (len(parts) - 1)
    sheet = Image.new("RGB", (length, along) if stacked else (along, length), (255, 0, 255))
    at = 0
    for part in parts:
        sheet.paste(part, (0, at) if stacked else (at, 0))
        at += part.size[1 - side] + gap
    file = _new_file("show")
    sheet.save(file, quality=92)
    return str(file)


_PICTURES = frozenset({".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"})


def _overlaid(sdk: Any, given: Sequence[Any]) -> tuple[list[Any], list[Any], list[Any]]:
    """(photos, cameras, objects) out of what an overlay was given, in any mix."""
    photos: list[Any] = []
    cameras: list[Any] = []
    objects: list[Any] = []
    lenses = {camera.handle for camera in sdk._cameras()[0]}
    for value in flat([value for value in given if not isinstance(value, dict)]):
        if isinstance(value, Path) or (isinstance(value, str) and Path(value).suffix.lower() in _PICTURES):
            photos.append(value)
            continue
        if isinstance(value, str) and set("*?") & set(value):
            found = [node for node in sdk.nodes(value) if node.handle not in lenses]
            if not found:
                raise ValueError(f"overlay: no object is named like {value!r}")
            objects += found
            continue
        node = sdk.nodes[value]
        (cameras if node.handle in lenses else objects).append(node)
    # The reply of a render or a capture stands for its picture.
    photos += [_image_path(value) for value in given if isinstance(value, dict)]
    return photos, cameras, objects


def _through(sdk: Any, given: Sequence[Any]) -> Any:
    """The camera an overlay looks through: the one given, the scene's only one, or the active view's."""
    if len(given) == 1:
        return given[0]
    every, active = sdk._cameras()
    names = ", ".join(repr(camera.name) for camera in every[:12])
    if given:
        raise ValueError(f"overlay looks through one camera, not {len(given)}")
    if not every:
        raise ValueError("overlay needs a camera that stands where the photo was taken; the scene has none")
    if len(every) > 1 and active is None:
        raise ValueError(f"overlay needs to know the camera, as in mx.overlay(photo, {every[0].name!r}): "
                         f"the scene has {names}")
    return every[0] if len(every) == 1 else active


def _some(names: Sequence[str], most: int = 6) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def overlay(
    photo: Any = None,
    *more: Any,
    camera: Any = None,
    objects: Any = None,
    crop: Sequence[float] | None = None,
    show: bool = True,
) -> dict[str, Any]:
    """Compare the model with a reference photo: the scene's visible edges, seen through its camera, drawn over it.

    mx.overlay("C:/refs/room.jpg")                                 all that the scene's camera sees
    mx.overlay("C:/refs/room.jpg", "Cam", ["Table", "Chair*"])     the edges of these and what is under them only
    mx.overlay("C:/refs/room.jpg", table, crop=(.2, .5, .6, .9))   that part of the photo, enlarged, drawn anew

    Quick, no render, and nothing in the scene or the views changes: look after every change. Where the model is
    right, the line covers the photo's own edge; where it is not, that edge shows beside the line. A line is where a
    render has the edge, to a pixel. What the other objects hide stays hidden. crop: left, top, right, bottom as
    fractions of the photo, 0-1. A rug's pile or dense foliage is drawn as one outline. result["file"] is the
    picture, result["left_out"] what has no line and why.
    """
    from PIL import Image

    from ..user_config import image_max_edge

    sdk = require_sdk("mx.overlay")
    _checked(crop)
    photos, cameras, wanted = _overlaid(sdk, [photo, *more, camera, objects])
    if camera is not None and not _overlaid(sdk, [camera])[1]:
        raise ValueError(f"overlay: {node_name(camera)!r} is no camera; the edges of objects are asked for with objects=")
    if len(photos) != 1 or photos[0] is None:
        raise ValueError('overlay takes one photo, as in mx.overlay("C:/refs/room.jpg", "Cam")')
    lens = _through(sdk, cameras)
    part, (width, height), box = _opened(photos[0], crop)
    # Lines are as wide as they look best in the picture that comes back with the reply; the file of a
    # whole photo keeps more of its pixels, and wider lines.
    seen = image_max_edge()
    longest = seen if crop is not None else min(max(max(part.size), seen), max(2000, seen))
    scale = longest / max(part.size)
    part = part.resize((max(8, round(part.width * scale)), max(8, round(part.height * scale))), Image.LANCZOS)
    pixels, told = sdk._overlay(
        lens, part.tobytes(), part.width, part.height, width / height,
        (box[0] / width, box[1] / height, box[2] / width, box[3] / height), longest / seen, wanted or None)
    file = _new_file("overlay")
    Image.frombytes("RGB", part.size, pixels).save(file, quality=92, subsampling=0)

    result = {"file": str(file), "size": list(part.size), "camera": lens.name, "drawn": len(told["drawn"])}
    left = {why.replace("_", " "): names for why, names in told["left"].items()}
    if wanted and told["unseen"]:
        left["out of sight"] = told["unseen"]
    if left:
        result["left_out"] = {why: names if len(names) <= 7 else [*names[:6], f"{len(names) - 6} more"]
                              for why, names in left.items()}
    if left.get("no surface"):
        warn(f"mx.overlay has no lines for {_some(left['no surface'])}: no mesh is there to draw. A scatter or a proxy "
             "gets its own only in a render, so check those in one.")
    if wanted and not told["drawn"]:
        warn("mx.overlay drew nothing: " + "; ".join(f"{_some(names)} {'is' if len(names) == 1 else 'are'} {why}"
                                                     for why, names in left.items()) + ".")
    wide, high = told["output"]
    if abs(width * high / (height * wide) - 1) > 0.01:
        result["note"] = (f"The photo is {width}x{height}, the render output {wide}x{high}. The lines are what a render "
                          "in the photo's shape shows: the camera's horizontal field of view across its width.")
    return _shown(result, show)


def _own_view() -> None:
    """Open the AGENT VIEWPORT when it is not, so a capture never moves the user's view."""
    try:
        if not call("agent_viewport", action="status").get("available"):
            call("agent_viewport", action="open")
    except (MaxToolError, AttributeError):
        pass  # no free panel: the capture takes the active view, and puts it back


# The angles a capture looks from, and what else they are called. "current" is the view as it is.
_VIEWS = {
    "three_quarter": ("3/4", "34", "iso", "isometric", "threequarter"), "perspective": ("persp",),
    **{name: () for name in ("front", "back", "left", "right", "top", "bottom", "current")},
}
_ANGLES = {_spelled: name for name, others in _VIEWS.items() for _spelled in (name.replace("_", ""), *others)}


def _angle(value: Any) -> Any:
    """A view name or an (x, y, z) direction as capture_multi_view takes it, else None."""
    if isinstance(value, str):
        return _ANGLES.get(value.strip().lower().replace("_", "").replace("-", "").replace(" ", ""))
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(isinstance(part, (int, float)) for part in value):
        return list(value)
    return None


def _aimed(*given: Any) -> tuple[list[Any], list[Any]]:
    """(objects, views) out of what a capture was given, in any mix."""
    objects: list[Any] = []
    views: list[Any] = []
    for value in given:
        if value is None:
            continue
        angle = _angle(value)
        if angle is not None:
            views.append(angle)
        elif isinstance(value, str) or is_node(value):
            objects.append(value)
        elif hasattr(value, "__iter__"):
            more, angles = _aimed(*value)
            objects += more
            views += angles
        else:
            raise ValueError(f"capture takes nodes, view names and (x, y, z) directions, not {value!r}")
    return objects, views


def capture(
    subject: Any = None,
    views: Any = None,
    shading: str | None = None,
    edges: bool | None = None,
    isolate: bool = False,
    frame_root: Node | str = "",
    max_width: int | None = None,
    max_height: int | None = None,
    source: str | None = None,
    capture_method: str | None = None,
    frames: Sequence[int] | None = None,
    frame_count: int | None = None,
    wait_seconds: int | None = None,
    job: str | None = None,
    show: bool = True,
) -> Any:
    """See the scene: a picture from several angles, or over time, that comes back with the script's reply.

    mx.capture()                                        front, right, back and top
    mx.capture("three_quarter", shading="clay", edges=True)
    mx.capture(chair)                                   framed on a node, by itself or its name, and what is under it
    mx.capture([seat, back], views=["front", "top"])    framed on several
    mx.capture(chair, (1, -1, .5), isolate=True)        from the front right and above, nothing else in the way
    mx.capture("current", frame_count=6)                motion

    views: names (front, back, left, right, top, bottom, perspective, three_quarter, current) or (x, y, z)
    directions the eye is in, seen from the subject. shading: smooth, flat, wireframe or clay. It uses the AGENT
    VIEWPORT, opened when needed, so the user's view stays put. result["file"] is the image; show=False only saves
    it. At most four images come back per script.
    """
    objects, angles = _aimed(subject, views)
    names = list(dict.fromkeys(node_name(one) for one in [*objects, *flat([frame_root or None])]))
    for name in names:
        if isinstance(subject, str) and name == subject and not answers("inspect_object", name=name):
            raise ValueError(f"{name!r} is neither an object in the scene nor a view; the views are {', '.join(_VIEWS)}")
    if source is None and job is None:
        _own_view()
    return _shown(call(
        "capture_multi_view",
        views=angles or None,
        shading=shading,
        edges=edges,
        isolate=isolate or None,
        frame_root=names[0] if len(names) == 1 else None,
        frame_names=names if len(names) > 1 else None,
        max_width=max_width,
        max_height=max_height,
        source=source,
        capture_method=capture_method,
        frames=_plain(frames),
        frame_count=frame_count,
        wait_seconds=wait_seconds,
        job=job,
    ), show)


def capture_viewport(
    max_width: int | None = None,
    max_height: int | None = None,
    source: str | None = None,
    capture_method: str | None = None,
    show: bool = True,
) -> Any:
    """Show one view as it is (the AGENT VIEWPORT when open, else the active one); saved to result["file"]."""
    return _shown(call(
        "capture_viewport",
        max_width=max_width,
        max_height=max_height,
        source=source,
        capture_method=capture_method,
    ), show)


_VFB_TARGETS = ("vray_vfb", "corona_vfb", "fstorm_vfb", "octane_vfb")


def capture_vfb(
    target: str,
    crop: Sequence[int] | None = None,
    max_width: int | None = None,
    max_height: int | None = None,
    show: bool = True,
) -> Any:
    """Show an open renderer VFB window (`vray_vfb`, `corona_vfb`, `fstorm_vfb` or `octane_vfb`).

    Never captures the desktop.
    """
    if target not in _VFB_TARGETS:
        raise ValueError(f"target must be one of {', '.join(_VFB_TARGETS)}, got {target!r}")
    return _shown(call(
        "capture_screen",
        enabled=True,
        target=target,
        crop=_plain(crop),
        max_width=max_width,
        max_height=max_height,
    ), show)


def open_viewport(start_minimized: bool = False, width: int | None = None, height: int | None = None) -> Any:
    """agent_viewport open: reserve the floating AGENT VIEWPORT and return its status."""
    return call("agent_viewport", action="open", start_minimized=start_minimized, width=width, height=height)


def frame(*targets: Any, padding: float | None = None) -> Any:
    """agent_viewport frame: fit these nodes (and descendants), or visible geometry when none are given."""
    names = [node_name(target) for target in flat(targets)] or None
    return call("agent_viewport", action="frame", frame_names=names, padding=padding)


def orbit(yaw: float = 0, pitch: float = 0) -> Any:
    """agent_viewport orbit: rotate yaw/pitch degrees about the framing target."""
    return call("agent_viewport", action="orbit", yaw=yaw, pitch=pitch)


def zoom(factor: float) -> Any:
    """agent_viewport zoom: factor < 1 moves closer, > 1 farther."""
    return call("agent_viewport", action="zoom", factor=factor)


def pan(x: float, y: float) -> Any:
    """agent_viewport pan: shift the view by x/y view-plane scene units."""
    return call("agent_viewport", action="pan", x=x, y=y)


def viewport_render(mode: str) -> Any:
    """agent_viewport render: start/switch live preview (octane_vfb|arnold|vray_ipr|vray_vfb|corona_vfb) or shaded to stop."""
    return call("agent_viewport", action="render", mode=mode)


def viewport_capture(crop: Sequence[int] | None = None, capture_method: str | None = None, show: bool = True) -> Any:
    """Show the agent panel or its visible VFB (agent_viewport capture); result["capture"]["file"] is the image.

    crop: [x, y, width, height] in VFB client pixels (VFB previews only).
    """
    return _shown(call(
        "agent_viewport",
        action="capture",
        crop=_plain(crop),
        capture_method=capture_method,
    ), show)


def viewport_stop_capture(crop: Sequence[int] | None = None, capture_method: str | None = None,
                          show: bool = True) -> Any:
    """Show the current preview image, then stop the owned preview (agent_viewport stop_capture)."""
    return _shown(call(
        "agent_viewport",
        action="stop_capture",
        crop=_plain(crop),
        capture_method=capture_method,
    ), show)


def pick(x: float, y: float, expected_view: str) -> Any:
    """agent_viewport pick: surface hit at normalized image x/y (0..1, top-left); result["hit"] or None.

    expected_view: the view_token of the capture the coordinates came from.
    """
    return call("agent_viewport", action="pick", x=x, y=y, expected_view=expected_view)


def viewport_status() -> Any:
    """agent_viewport status: ownership, capture readiness, camera and render state."""
    return call("agent_viewport", action="status")


def release_viewport() -> Any:
    """agent_viewport release: hide the owned AGENT VIEWPORT panel."""
    return call("agent_viewport", action="release")


def look(
    eye: Sequence[float] | None = None,
    target: Sequence[float] | None = None,
    view: str | None = None,
    frame_names: Node | str | Sequence[Node | str] | None = None,
    fov: float | None = None,
    padding: float | None = None,
    shading: str | None = None,
    edges: bool | None = None,
    grid: bool | None = None,
    source: str | None = None,
) -> Any:
    """set_viewport: place the view at world `eye` looking at `target`, or set a named view (agent view when open).

    eye and target go together and need view perspective or orthographic; frame_names fits those nodes.
    """
    return call(
        "set_viewport",
        view=view,
        eye=_plain(eye),
        target=_plain(target),
        frame_names=_names(frame_names),
        fov=fov,
        padding=padding,
        shading=shading,
        edges=edges,
        grid=grid,
        source=source,
    )
