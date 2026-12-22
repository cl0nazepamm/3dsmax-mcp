"""What a script's reply says about the meshes it made or moved: what floats, what overlaps, what flickers.

A script that builds something seldom measures it, and a picture hides a part that stops short of its neighbour.
So the runner compares the visible meshes before and after a script and measures the ones that changed against
what is around them. These are observations, a lamp may well hang in the air: the reply words them that way.
"""

from __future__ import annotations

import os
import time
from typing import Any, Iterable, Optional

Bounds = tuple  # (x0, y0, z0, x1, y1, z1)

# Past these the check costs more than it tells, and is left out.
MOST_CHANGED = 400
MOST_PAIRS = 400_000
MOST_FACES = 60_000
SECONDS = 1.0

SHOWN = 5
# Parts this close, as a share of the smaller one, are set against each other: round shapes made of flat faces
# never meet exactly.
CLOSE = 0.01
# How far one part goes into another, as a share of the thinner one, before it is worth a word.
DEEP = 0.1
# What an agent was told of a scene already, by the agent and the scene's file: the parts of a line, by name, since
# building anew gives new handles. A script run again and again hears of each once.
_told: dict[tuple[str, str], set[tuple[str, ...]]] = {}
# Files brought in are someone's finished work, not parts to check.
BRING_IN = ("import", "merge")


def bounds(sdk: Any) -> dict[int, Bounds]:
    """The world bounds of every visible mesh by handle; empty where the sdk cannot tell."""
    listed = getattr(sdk, "_visible_bounds", None)
    return dict(listed()) if listed is not None else {}


class Watch:
    """The meshes as they are before a script, and the lines on them after it. An extra: it never fails the script."""

    def __init__(self, sdk: Any, rt: Any, before: Optional[dict[int, Bounds]] = None, agent: str = "") -> None:
        self.sdk, self.rt, self.before, self.path, self.started = sdk, rt, before, "", time.time()
        self.agent = agent
        if sdk is None:
            return
        try:
            self.path = self._path()
            if before is None:
                self.before = bounds(sdk)
        except Exception:  # noqa: BLE001 - a plugin object that fails to evaluate, for one
            self.before = None

    def _path(self) -> str:
        return f"{self.rt.maxFilePath}{self.rt.maxFileName}"

    def _opened(self) -> bool:
        """Whether the script opened the scene that is there now, and did not just save it."""
        path = self._path()
        if not os.path.isfile(path) or os.path.getmtime(path) >= self.started:
            return False
        return path != self.path or bool(self.before) and not set(self.before or ()) & set(bounds(self.sdk))

    def lines(self, calls: str) -> Optional[list[str]]:
        """What to say after a script that made these calls."""
        if self.sdk is None or self.before is None or any(word in calls for word in BRING_IN):
            return None
        try:
            if self._opened():
                return None
            if not self.before:  # a scene begun anew
                _told.pop((self.agent, self._path()), None)
            return report(self.sdk, self.before, _told.setdefault((self.agent, self._path()), set()))
        except Exception:  # noqa: BLE001
            return None


def settle(sdk: Any, before: Optional[dict[int, Bounds]], pending: Iterable[dict[int, Bounds]]) -> None:
    """A script changed the scene from `before`: take that over into the `pending` starts of other agents' checks,
    which would else measure its work as theirs."""
    pending = list(pending)
    if sdk is None or before is None or not pending:
        return
    now = bounds(sdk)
    for start in pending:
        for handle in before.keys() - now.keys():
            start.pop(handle, None)
        start.update({handle: box for handle, box in now.items() if before.get(handle) != box})


def _diagonal(box: Bounds) -> float:
    return sum((box[k + 3] - box[k]) ** 2 for k in range(3)) ** 0.5


def _thickness(box: Bounds) -> float:
    return min(box[k + 3] - box[k] for k in range(3))


def _apart(a: Bounds, b: Bounds) -> float:
    """The distance between two boxes, 0 where they meet."""
    return sum(max(a[k] - b[k + 3], b[k] - a[k + 3], 0.0) ** 2 for k in range(3)) ** 0.5


def _meet(a: Bounds, b: Bounds, pad: float) -> bool:
    return (a[0] - pad <= b[3] and b[0] - pad <= a[3] and a[1] - pad <= b[4] and b[1] - pad <= a[4]
            and a[2] - pad <= b[5] and b[2] - pad <= a[5])


def _names(names: Iterable[str]) -> str:
    listed = sorted(names)
    more = len(listed) - SHOWN
    return ", ".join(listed[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _amount(value: float) -> str:
    return f"{value:.3g}"


class _Joined:
    """Which parts hang together: a union of handles."""

    def __init__(self, handles: Iterable[int]) -> None:
        self.up = {handle: handle for handle in handles}

    def root(self, handle: int) -> int:
        while self.up[handle] != handle:
            self.up[handle] = self.up[self.up[handle]]
            handle = self.up[handle]
        return handle

    def join(self, a: int, b: int) -> None:
        self.up[self.root(a)] = self.root(b)


class _News:
    """Sorts what a check finds into what is new and what was told before."""

    def __init__(self, told: set[tuple[str, ...]]) -> None:
        self.told, self.found, self.old = told, set(), 0

    def new(self, kind: str, *names: str) -> bool:
        key = (kind, *sorted(names))
        self.found.add(key)
        if key in self.told:
            self.old += 1
            return False
        return True

    def settle(self, checked: set[str]) -> None:
        """Forget what was told of parts just checked that no longer holds, so it is news if it comes back."""
        self.told.difference_update({key for key in self.told if key not in self.found and checked.intersection(key[1:])})
        self.told.update(self.found)


def report(sdk: Any, before: dict[int, Bounds], told: Optional[set[tuple[str, ...]]] = None) -> Optional[list[str]]:
    """Lines on the meshes that changed since `before`, or None when there is nothing to compare.

    told: what earlier reports said of this scene, which is counted and not said again; this one's is added.
    """
    now = bounds(sdk)
    changed = {handle: box for handle, box in now.items() if before.get(handle) != box}
    if not changed or len(now) < 2 or len(changed) > MOST_CHANGED or len(changed) * len(now) > MOST_PAIRS:
        return None
    # How far to look for a neighbour: a part's own scale, so a watch and a house both work.
    near = max(CLOSE * max(map(_diagonal, changed.values())), 1e-6)
    around = {handle: box for handle, box in now.items()
              if any(handle != other and _meet(box, one, near) for other, one in changed.items())}
    joined = _Joined([*changed, *around])
    pairs: list[Any] = []
    whole = True
    if around:
        node = {n.handle: n for n in sdk.nodes if n.handle in changed or n.handle in around}
        found = sdk.contacts([node[handle] for handle in changed], against=[node[handle] for handle in around],
                             near_gap=near, max_faces=MOST_FACES, time_budget=SECONDS)
        pairs, whole = found["pairs"], found["complete"]
        # A mesh too heavy to measure counts as touching what its bounds meet.
        for row in found["skipped"]:
            heavy = row["node"].handle
            for handle in joined.up:
                if handle in now and heavy in now and _meet(now[heavy], now[handle], near):
                    joined.join(heavy, handle)
    for row in pairs:
        a, b = row["a"].handle, row["b"].handle
        if row["status"] != "near_gap" or row["gap"] <= CLOSE * min(_diagonal(now[a]), _diagonal(now[b])):
            joined.join(a, b)
    news = _News(set() if told is None else told)
    name = {n.handle: n.name for n in sdk.nodes if n.handle in now}
    lines = _floating(name, now, changed, joined, pairs, news) if whole else []
    lines += _overlapping(now, pairs, news)
    lines += _flickering(pairs, news)
    if whole:
        news.settle({name[handle] for handle in changed if handle in name})
    else:
        news.told.update(news.found)
    if not whole and news.new("time"):
        news.told.add(("time",))
        lines.append("Too much to measure in the time a reply has: mx.contacts(nodes) checks the parts you name.")
    if lines:
        return lines
    if news.old:
        return [f"Nothing new; {news.old} thing{'s' if news.old != 1 else ''} told before still hold{'s' if news.old == 1 else ''}."]
    many = len(changed)
    return [f"{many} new or moved mesh{'es' if many != 1 else ''}: none float, none go through each other."]


def _floating(name: dict[int, str], now: dict[int, Bounds], changed: dict[int, Bounds], joined: _Joined,
              pairs: list[Any], news: _News) -> list[str]:
    ground = max(0.0, min(box[2] for box in now.values()))
    groups: dict[int, list[int]] = {}
    for handle in joined.up:
        groups.setdefault(joined.root(handle), []).append(handle)
    loose = []
    for members in groups.values():
        # What was there before holds up what now touches it.
        if any(handle not in changed for handle in members):
            continue
        low = min(now[handle][2] for handle in members)
        if low <= ground + CLOSE * max(_diagonal(now[handle]) for handle in members):
            continue
        if news.new("floats", *(name[handle] for handle in members)):
            loose.append(members)
    if not loose:
        return []
    lines = []
    for members in sorted(loose, key=len, reverse=True)[:SHOWN]:
        inside = set(members)
        gaps = [(row["gap"], (row["b"] if row["a"].handle in inside else row["a"]).handle, "") for row in pairs
                if (row["a"].handle in inside) != (row["b"].handle in inside) and row["gap"] is not None]
        if not gaps:
            gaps = [(_apart(now[handle], box), other, "at least ") for other, box in now.items() if other not in inside
                    for handle in members]
        nearest = min(gaps, default=None)
        lines.append(f"Touches nothing: {_names(name[handle] for handle in members)}" +
                     (f"; nearest is {name[nearest[1]]}, {nearest[2]}{_amount(nearest[0])} away" if nearest else "") + ".")
    if len(loose) > SHOWN:
        lines.append(f"{len(loose) - SHOWN} more parts or groups of parts touch nothing.")
    return lines


def _overlapping(now: dict[int, Bounds], pairs: list[Any], news: _News) -> list[str]:
    deep = []
    for row in pairs:
        if row["status"] not in ("penetrating", "intersecting"):
            continue
        a, b = now[row["a"].handle], now[row["b"].handle]
        thin = min(part for part in (_thickness(a), _thickness(b), _diagonal(a), _diagonal(b)) if part > 0)
        if row["status"] == "penetrating" and row["depth"] < DEEP * thin:
            continue
        if not news.new("overlap", row["a"].name, row["b"].name):
            continue
        if row["status"] == "intersecting":
            deep.append((0.0, f"{row['a'].name} and {row['b'].name} cross"))
        else:
            deep.append((row["depth"] / thin, f"{row['a'].name} and {row['b'].name} by {_amount(row['depth'])}"))
    if not deep:
        return []
    deep.sort(key=lambda entry: -entry[0])
    more = len(deep) - SHOWN
    return ["Go into each other (fine where one is meant to sit in the other): " +
            "; ".join(text for _, text in deep[:SHOWN]) + (f"; and {more} more pairs" if more > 0 else "") + "."]


def _look(node: Any) -> Any:
    material = node.material
    return tuple(node.color) if material is None else material


def _flickering(pairs: list[Any], news: _News) -> list[str]:
    same = [f"{row['a'].name} and {row['b'].name}" for row in pairs
            if row.get("coplanar_faces") and _look(row["a"]) != _look(row["b"])
            and news.new("flicker", row["a"].name, row["b"].name)]
    if not same:
        return []
    more = len(same) - SHOWN
    return ["Have faces in the same place, which flicker; move one out a little: " + "; ".join(same[:SHOWN]) +
            (f"; and {more} more pairs" if more > 0 else "") + "."]
