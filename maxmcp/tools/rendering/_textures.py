"""Pictures saved again since the renderer read them.

Arnold keeps a picture for as long as 3ds Max runs, under the name of its .tx or of the
picture itself, so a render goes on showing what the file held before it was overwritten,
and the .tx cannot be replaced while Arnold has it open. A preset with `textures` says which
renderer settings name the .tx folder; rendering once with another folder reads them anew.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

PICTURES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".hdr", ".tga", ".bmp", ".psd"}
KEEP_DAYS = 2

# (3ds Max, picture) -> when the picture was last written, as the renderer read it.
_read: dict[tuple[str, str], int] = {}
# The same, of the pictures a render was already said to have read again.
_told: dict[tuple[str, str], int] = {}


def _root() -> Path:
    return Path(tempfile.gettempdir()) / "3dsmax-mcp" / "tx"


def _used(client: Any, binding: dict[str, str]) -> tuple[str, bool, str, dict[str, int]]:
    """(this 3ds Max, whether .tx files are built, their folder, {picture: time written})."""
    script = ('(local s = stringstream ""; local r = renderers.current; '
              f'format "%\n%\n%\n" (windows.getMAXHWND()) r.{binding["build"]} r.{binding["folder"]} to:s; '
              'for f in usedMaps() do format "%\n" f to:s; s as string)')
    lines = str(client.send_command(script, cmd_type="maxscript").get("result", "")).splitlines()
    if len(lines) < 3:
        return "", False, "", {}
    pictures = {}
    for path in lines[3:]:
        if os.path.splitext(path)[1].lower() in PICTURES:
            try:
                pictures[os.path.normpath(path)] = os.stat(path).st_mtime_ns
            except OSError:
                pass  # missing: the renderer says so itself
    return lines[0], lines[1] == "true", "" if lines[2] in ("undefined", "") else lines[2], pictures


def _inside(folder: str, picture: str) -> str:
    """Where the .tx of a picture goes: beside it, or in the folder under the picture's own path."""
    home = os.path.dirname(picture)
    return os.path.join(folder, os.path.splitdrive(home)[1].lstrip("\\/")) if folder else home


def _caches(folder: str, pictures: dict[str, int]) -> dict[str, list[tuple[str, float]]]:
    """The .tx files there are of each picture (one per color space), with their times."""
    found: dict[str, list[tuple[str, float]]] = {}
    homes: dict[str, list[str]] = {}
    for picture in pictures:
        homes.setdefault(os.path.dirname(picture), []).append(picture)
    for group in homes.values():
        home = _inside(folder, group[0])
        try:
            files = [(entry.name, entry.stat().st_mtime) for entry in os.scandir(home) if entry.name.lower().endswith(".tx")]
        except OSError:
            continue
        # door.png and door_color.png: door_color_sRGB_... belongs to the longer name.
        stems = sorted(((os.path.splitext(os.path.basename(p))[0].lower(), os.path.splitext(p)[1].lower(), p) for p in group),
                       key=lambda item: -len(item[0]))
        for name, written in files:
            low = name.lower()
            owner = next((p for stem, ext, p in stems
                          if low == stem + ".tx" or low.startswith(stem) and low.endswith(ext + ".tx")
                          and low[len(stem):len(stem) + 1] in ("_", ".")), None)
            if owner:
                found.setdefault(owner, []).append((os.path.join(home, name), written))
    return found


def _open(path: str) -> bool:
    """Whether a program has the file open, so that it cannot be replaced."""
    try:
        os.rename(path, path)
        return False
    except OSError:
        return True


def _outdated(written: int, cache: float) -> bool:
    return written // 1_000_000_000 > int(cache)  # a .tx takes its picture's time, in whole seconds


def refresh(client: Any, binding: dict[str, str]) -> tuple[dict[str, Any], list[str], Any]:
    """(renderer settings for this render, pictures that changed since the last one, what to call once it has rendered)."""
    instance, builds, folder, pictures = _used(client, binding)
    if not pictures:
        return {}, [], lambda: None
    caches = _caches(folder, pictures) if builds else {}
    changed = [p for p, written in pictures.items()
               if _read.get((instance, p), written) != written
               or any(_outdated(written, at) and _open(tx) for tx, at in caches.get(p, ()))]
    if not changed:
        return {}, [], lambda: _read.update({(instance, p): written for p, written in pictures.items()})
    now = {(instance, p): pictures[p] for p in changed}
    news = [p for p in changed if _told.get((instance, p)) != pictures[p]]
    # A folder for exactly these files as they are now: rendering them again finds it filled.
    key = hashlib.sha1(repr(sorted(pictures.items())).encode("utf-8")).hexdigest()[:16]
    fresh = _root() / key
    if not fresh.is_dir():
        _forget_old()
        fresh.mkdir(parents=True, exist_ok=True)
        for picture, files in caches.items():  # what is still right need not be built again
            for tx, at in files:
                if picture not in changed and not _outdated(pictures[picture], at):
                    home = _inside(str(fresh), picture)
                    try:
                        os.makedirs(home, exist_ok=True)
                        os.link(tx, os.path.join(home, os.path.basename(tx)))
                    except OSError:
                        pass  # another drive: the renderer builds it
    else:
        os.utime(fresh)
    return {binding["build"]: True, binding["folder"]: str(fresh).replace("\\", "/")}, news, lambda: _told.update(now)


def _forget_old() -> None:
    try:
        for entry in os.scandir(_root()):
            if entry.is_dir() and time.time() - entry.stat().st_mtime > KEEP_DAYS * 86400:
                shutil.rmtree(entry.path, ignore_errors=True)
    except OSError:
        pass
