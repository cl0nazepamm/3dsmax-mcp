"""3ds Max's window while a script holds its main thread: it stays alive, says who is at work, and Esc stops the script.

Windows calls a window "Not Responding" when its thread has not asked for a message in five seconds, and a script runs
on that very thread, so a long one looks like a crash. From QUIET_S on this asks once a second, between two lines of
the script. It only looks: what the user does is never carried out inside the script's undo step, and clicks made at a
window that could not answer are dropped at the end rather than landing on whatever is there by then.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from typing import Any, Optional

from ..mx._script import Stopped

QUIET_S = 2.0
SAY_S = 1.0
_ESCAPE = 0x1B
_BUTTONS = (1, 2, 4, 5, 6)
# Mouse buttons and wheel, on the window and on its frame, and the keyboard.
_INPUT = ((0x0201, 0x020E), (0x00A1, 0x00AD), (0x0100, 0x0109))
_PENDING = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


class _User32:
    """What this needs of Windows; a test puts its own in its place."""

    def __init__(self) -> None:
        self.dll = ctypes.WinDLL("user32")
        self.dll.GetForegroundWindow.restype = wintypes.HWND
        self.dll.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.dll.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.dll.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        self.dll.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                          wintypes.UINT]
        self.dll.GetAsyncKeyState.restype = self.dll.GetKeyState.restype = ctypes.c_short

    def title(self, hwnd: int) -> str:
        text = ctypes.create_unicode_buffer(1024)
        self.dll.GetWindowTextW(hwnd, text, len(text))
        return text.value

    def set_title(self, hwnd: int, text: str) -> None:
        self.dll.SetWindowTextW(hwnd, text)

    def ask(self) -> None:
        """Ask for a message and leave it: the thread answers, as far as Windows is concerned."""
        self.dll.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)

    def drop_input(self) -> None:
        message = wintypes.MSG()
        for first, last in _INPUT:
            while self.dll.PeekMessageW(ctypes.byref(message), None, first, last, 1):
                pass

    def escape(self) -> bool:
        """Whether Esc went down since the last call, and 3ds Max is the window in front."""
        down = self.dll.GetAsyncKeyState(_ESCAPE) & 0x8001
        process = wintypes.DWORD()
        self.dll.GetWindowThreadProcessId(self.dll.GetForegroundWindow(), ctypes.byref(process))
        return bool(down) and process.value == os.getpid()

    def button(self, now: bool = False) -> bool:
        """Whether a mouse button is held: as the messages read so far have it, or `now`, on the mouse itself."""
        state = self.dll.GetAsyncKeyState if now else self.dll.GetKeyState
        return any(state(key) & 0x8000 for key in _BUTTONS)

    def between_lines(self, call: Any) -> None:
        """Have Python call `call` on the main thread, between two instructions of the script."""
        ctypes.pythonapi.Py_AddPendingCall(call, None)


class Window:
    """Around one script, on the main thread; beat() is called every quarter second by the script's timekeeper thread."""

    def __init__(self, rt: Any, who: str, user32: Any = None) -> None:
        self.who, self.hwnd, self.started, self.said = who, 0, time.monotonic(), 0.0
        self.title = self.ours = ""
        self.held = False
        self._call = _PENDING(self._say)
        try:
            self.user32 = user32 or _User32()
            self.hwnd = int(rt.windows.getMAXHWND())
            self.held = self.user32.button()
        except Exception:  # noqa: BLE001 - an extra: a script runs without it
            self.hwnd = 0

    def beat(self) -> Optional[type]:
        """Stopped once the user pressed Esc, which counts from when the title bar offers it."""
        if not self.hwnd:
            return None
        now = time.monotonic()
        escape = self.user32.escape()
        if now - self.started < QUIET_S:
            return None
        if escape and self.ours:
            return Stopped
        if now - self.said >= SAY_S:
            self.said = now
            self.user32.between_lines(self._call)
        return None

    def _say(self, _: Any) -> int:
        try:
            title = self.user32.title(self.hwnd)
            if title != self.ours:  # 3ds Max's own: at first, and when the script opened or saved a scene
                self.title = title
            self.ours = f"{self.title}   |   {self.who} is working, {time.monotonic() - self.started:.0f} s. Esc stops it."
            self.user32.set_title(self.hwnd, self.ours)
            self.user32.ask()
        except Exception:  # noqa: BLE001
            pass
        return 0

    def close(self) -> None:
        """The script is over: the title goes back, and what the user did at the busy window is dropped."""
        if not self.ours:
            return
        try:
            if self.user32.title(self.hwnd) == self.ours:
                self.user32.set_title(self.hwnd, self.title)
            # A button held across either end would lose one half of its click.
            if not self.held and not self.user32.button(now=True):
                self.user32.drop_input()
        except Exception:  # noqa: BLE001
            pass
        self.ours = ""
