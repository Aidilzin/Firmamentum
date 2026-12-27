"""The terminal around the full-screen shell: what it was before, and how to give it back.

`Terminal.enter` remembers the title, the console modes and which screen was on; `restore` puts it all back, whatever the application did or
did not get to. It works from a signal handler, may be called more than once, and never raises: it is the last thing that
stands between a crash and a terminal that shows nothing or swallows the mouse. Only the thread that draws may call it.

A crash of the process itself (or a kill from outside) cannot be caught here; `reset` in most shells, or a new tab, is the way out."""

from __future__ import annotations

import os
import sys
from typing import Any

from prompt_toolkit.output import Output

ALT_ON, ALT_OFF = "\x1b[?1049h", "\x1b[?1049l"
MOUSE_MODES = (1000, 1002, 1006)  # clicks and the wheel, moves with a button down, wide coordinates. Never 1003: every move of the mouse
# closed first: a held-back update, the mouse, bracketed paste, application cursor keys, colours, the cursor's shape and visibility
QUIET = "\x1b[?2026l" + "".join(f"\x1b[?{m}l" for m in (1000, 1002, 1003, 1006, 1015)) + "\x1b[?2004l\x1b[?1l\x1b[0m\x1b[0 q\x1b[?25h"


class Terminal:
    """The screen of `output`, for one application. Pass the application the same `output`."""

    def __init__(self, output: Output, mouse: bool = True) -> None:
        self.output = output
        self._modes: Any = None
        self._title: str | None = None
        self._entered = False
        self._other = False  # the alternate screen is on
        # The application turns these on and off itself; it must not do it twice, or in a way of its own.
        output.enter_alternate_screen = self._screen_on  # type: ignore[method-assign]
        output.quit_alternate_screen = self._screen_off  # type: ignore[method-assign]
        output.enable_mouse_support = self._mouse_on if mouse else lambda: None  # type: ignore[method-assign]
        output.disable_mouse_support = self._mouse_off if mouse else lambda: None  # type: ignore[method-assign]

    def enter(self) -> None:
        self._modes, self._title = _read_modes(), _read_title()
        self._entered = True

    def restore(self) -> None:
        if not self._entered:
            return
        self._entered = False
        for step in (self._quiet, self._screen_off, self.output.flush, self._title_back, lambda: _write_modes(self._modes)):
            try:
                step()
            except Exception:  # noqa: BLE001 - the next step may still work
                pass

    def __enter__(self) -> Terminal:
        self.enter()
        return self

    def __exit__(self, *exc) -> None:
        self.restore()

    # ---- what the application calls ----
    def _screen_on(self) -> None:
        if not self._other:
            self._other = True
            self.output.write_raw(ALT_ON + "\x1b[H")

    def _screen_off(self) -> None:
        if self._other:  # a second one would move the cursor of the old screen
            self._other = False
            self.output.write_raw(ALT_OFF)

    def _mouse_on(self) -> None:
        self.output.write_raw("".join(f"\x1b[?{m}h" for m in MOUSE_MODES))

    def _mouse_off(self) -> None:
        self.output.write_raw("".join(f"\x1b[?{m}l" for m in MOUSE_MODES))

    # ---- giving it back ----
    def _quiet(self) -> None:
        self.output.write_raw(QUIET)

    def _title_back(self) -> None:
        self.output.set_title(self._title or "")
        self.output.flush()


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.GetStdHandle.restype = wintypes.HANDLE
    _k32.GetStdHandle.argtypes = [wintypes.DWORD]
    _k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.GetConsoleTitleW.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
    _STD = (-10 & 0xFFFFFFFF, -11 & 0xFFFFFFFF)  # input, output

    def _read_modes() -> list[tuple[int, int]]:
        out = []
        for std in _STD:
            mode = wintypes.DWORD()
            if _k32.GetConsoleMode(_k32.GetStdHandle(std), ctypes.byref(mode)):
                out.append((std, mode.value))
        return out

    def _write_modes(modes: list[tuple[int, int]] | None) -> None:
        for std, mode in modes or ():
            _k32.SetConsoleMode(_k32.GetStdHandle(std), mode)

    def _read_title() -> str | None:
        buf = ctypes.create_unicode_buffer(1024)
        return buf.value if _k32.GetConsoleTitleW(buf, 1024) else None

else:

    def _read_modes() -> Any:
        try:
            import termios

            return termios.tcgetattr(sys.stdin.fileno()) if os.isatty(sys.stdin.fileno()) else None
        except (ImportError, OSError, ValueError):
            return None

    def _write_modes(modes: Any) -> None:
        if modes is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, modes)

    def _read_title() -> str | None:
        return None  # a Unix terminal has no way to ask that every one of them answers
