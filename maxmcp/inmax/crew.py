"""Several agents building one scene: who made what, and who changed whose.

Scripts run one at a time, so whatever differs after a script is its doing. Each agent hears, with its own reply,
when it changed what another one made, and with its next reply what others did to its objects meanwhile. Nothing is
forbidden: the agent that puts the parts together has to touch them all.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Iterable, Optional

# An agent not heard of for this long has finished: changing what it made is ordinary work, not a clash.
ACTIVE_S = 900
MOST_WATCHED = 2000  # objects of other agents compared around a script
MOST_KEPT = 64  # agents remembered
SHOWN = 6


class Member:
    """An agent: a name within a chat (`session`, an MCP server process), "" for a chat's own main agent."""

    def __init__(self, session: str, name: str) -> None:
        self.session, self.name = session, name
        self.made: set[int] = set()
        self.since = self.seen = 0.0  # its first script, and its last
        self.met: set[tuple[str, str]] = set()
        # What others did to its objects since its last reply: {who: {"deleted" | "changed": names}}
        self.news: dict[str, dict[str, set[str]]] = {}
        self.told: set[tuple[str, str, str]] = set()

    def called(self, session: str) -> str:
        """Its name to an agent of that chat."""
        if session == self.session:
            return self.name or "main agent"
        return f"{self.name or 'main agent'} of another chat"


_members: OrderedDict[tuple[str, str], Member] = OrderedDict()
current: Optional[Member] = None  # whose script is running, or ran last


def member(session: str, name: str) -> Member:
    found = _members.setdefault((session, name), Member(session, name))
    _members.move_to_end((session, name))
    while len(_members) > MOST_KEPT:
        _members.popitem(last=False)
    return found


def _names(names: Iterable[str]) -> str:
    listed = sorted(names)
    more = len(listed) - SHOWN
    return ", ".join(listed[:SHOWN]) + (f" and {more} more" if more > 0 else "")


class Turn:
    """One script of one agent: the scene before it, and what to say after it. An extra: it never fails the script."""

    def __init__(self, sdk: Any, me: Member, now: Optional[float] = None) -> None:
        self.sdk, self.me, self.now = sdk, me, time.monotonic() if now is None else now
        me.since = me.since or self.now
        self.others = [m for m in _members.values() if m is not me and m.made and self.now - m.seen < ACTIVE_S]
        # Another chat is at work beside this one only when it sent a script since this one began: a client that
        # started its server anew would else take its own earlier work for a stranger's.
        self.beside = [m for m in self.others if m.session == me.session or m.seen > me.since]
        self.names: dict[int, str] = {}
        self.looks: dict[int, Any] = {}
        try:
            self.names = self._scene()
            self.looks = self._look(self.names)
        except Exception:  # noqa: BLE001 - a plugin object that fails to evaluate, for one
            self.sdk = None

    def _scene(self) -> dict[int, str]:
        return {} if self.sdk is None else {node.handle: node.name for node in self.sdk.nodes}

    def _look(self, names: dict[int, str]) -> dict[int, Any]:
        """Where each object of the others is, its size and its material."""
        theirs = {handle for other in self.others for handle in other.made if handle in names}
        if not theirs or len(theirs) > MOST_WATCHED:
            return {}
        boxes = dict(self.sdk._visible_bounds())
        return {node.handle: (boxes.get(node.handle), getattr(node.material, "handle", None))
                for node in self.sdk.nodes if node.handle in theirs}

    def lines(self) -> list[str]:
        """What this agent should know of the others, once its script is over and its undo step closed."""
        if self.sdk is None:
            return []
        try:
            return self._lines()
        except Exception:  # noqa: BLE001
            return []

    def _lines(self) -> list[str]:
        me, names = self.me, self._scene()
        # An object that is back by an undo stays its maker's: 3ds Max never gives a handle out twice.
        known = {handle for other in _members.values() for handle in other.made}
        new = {handle: name for handle, name in names.items() if handle not in self.names and handle not in known}
        looks = self._look(names)
        me.seen = time.monotonic()
        me.made |= new.keys()
        lines = [self._meanwhile(who, did) for who, did in me.news.items()]
        me.news = {}
        did: dict[str, list[str]] = {"deleted": [], "changed": []}
        for other in self.others:
            who = other.called(me.session)
            gone = {self.names[handle] for handle in other.made if handle not in names and handle in self.names}
            changed = {names[handle] for handle, look in looks.items()
                       if handle in other.made and handle in self.looks and look != self.looks[handle]}
            for kind, hit in (("deleted", gone), ("changed", changed)):
                if not hit:
                    continue
                other.news.setdefault(me.called(other.session), {}).setdefault(kind, set()).update(hit)
                if other not in self.beside:
                    continue
                fresh = {name for name in hit if (kind, who, name) not in me.told}
                me.told.update((kind, who, name) for name in fresh)
                if fresh:
                    did[kind].append(f"{_names(fresh)} (made by {who})")
        for kind, found in did.items():
            if found:
                lines.append(f"This script {kind} what another agent made: {'; '.join(found)}.")
        own = set(new.values())
        same = {f"{names[handle]} ({other.called(me.session)})" for other in self.beside for handle in other.made
                if names.get(handle) in own}
        if same:
            lines.append(f"Another agent has objects of the same name: {_names(same)}. Rename yours, so a name finds the right one.")
        there = {(other.session, other.name): (other.called(me.session), len(other.made & names.keys()))
                 for other in self.beside if (other.session, other.name) not in me.met}
        there = {key: entry for key, entry in there.items() if entry[1]}
        if there:
            me.met |= there.keys()
            lines.append("Also at work in this scene: " + ", ".join(
                f"{who} ({count} object{'s' if count != 1 else ''})" for who, count in there.values())
                + ". mx.agents() has their objects.")
        return lines

    @staticmethod
    def _meanwhile(who: str, did: dict[str, set[str]]) -> str:
        return f"Since your last script {who} " + " and ".join(
            f"{kind} your {_names(names)}" for kind, names in did.items()) + "."


def objects(sdk: Any) -> dict[str, list[Any]]:
    """The nodes each agent made that are still there, by its name to the one asking, still at work or not."""
    node = {n.handle: n for n in sdk.nodes}
    session = current.session if current else ""
    made = {m.called(session): [node[handle] for handle in sorted(m.made) if handle in node] for m in _members.values()}
    return {who: nodes for who, nodes in made.items() if nodes}
