"""Find out whether the terminal background is dark or light, by asking the terminal (OSC 11).

The query is `ESC ] 11 ; ? ESC \\`; a terminal that supports it (Windows Terminal, VS Code, iTerm2, kitty, xterm, ...) answers
`ESC ] 11 ; rgb:RRRR/GGGG/BBBB BEL` on stdin. One that does not answer simply times out and we return None, so the caller keeps
its default. Only the interactive shell asks, once at launch, before prompt_toolkit takes over the console.

`parse_reply` and `classify` are pure; `query_terminal` is the only function that touches the console."""

from __future__ import annotations

import os
import re
import sys
import time
from typing import Callable

from .theme import console_has_rounded_corners

QUERY = "\x1b]11;?\x1b\\"
TIMEOUT_S = 0.25  # a terminal that answers does so in a few milliseconds
QUIET_S = 0.01  # after a whole answer, how long the input must stay quiet before we stop taking things off it
SETTLE_S = 0.05 # after a timeout, input that is still on its way is taken off the console too
_REPLY = re.compile(r"\x1b\]11;rgba?:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})")
_END = ("\x07", "\x1b\\")  # BEL or ST ends the reply


def parse_reply(reply: str) -> tuple[float, float, float] | None:
    """(r, g, b), each 0..1, from a terminal's answer; None when it is not one. A component has 1 to 4 hex digits."""
    m = _REPLY.search(reply or "")
    if not m:
        return None
    return tuple(int(c, 16) / (16 ** len(c) - 1) for c in m.groups())  # type: ignore[return-value]


def classify(rgb: tuple[float, float, float]) -> str:
    """`light` or `dark` by perceived brightness (Rec. 709 weights on the colour as the terminal reports it)."""
    r, g, b = rgb
    return "light" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5 else "dark"


def detect_background(query: Callable[[], str | None] | None = None) -> str | None:
    """`dark`, `light` or None (unknown). Never raises: any failure of the console is just 'unknown'."""
    try:
        reply = (query or query_terminal)()
    except Exception:
        return None
    rgb = parse_reply(reply or "")
    return classify(rgb) if rgb else None


def usable(env: dict | os._Environ | None = None, platform: str | None = None) -> bool:
    """False where asking makes no sense: not a real terminal, no colour wanted, a terminal that says it is dumb, or the classic
    Windows console (the PowerShell 5.1 window), which never answers: the same test that picks square corners."""
    env = os.environ if env is None else env
    if env.get("NO_COLOR") or env.get("TERM") == "dumb" or not console_has_rounded_corners(env, platform):
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def query_terminal(timeout: float = TIMEOUT_S) -> str | None:
    """Send the query and collect the answer for at most `timeout` seconds. The console mode is always put back."""
    if not usable():
        return None
    return _query_windows(timeout) if os.name == "nt" else _query_posix(timeout)


def collect(read_available: Callable[[], str], timeout: float = TIMEOUT_S, settle: float = SETTLE_S,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> str:  # fmt: skip
    """Everything the console sends back to the query. `read_available` returns what is waiting right now ('' when nothing is).
    Whether the answer came or the wait timed out, the console input is left empty: after a complete answer what is still
    waiting is taken off at once, after a timeout the input is watched for `settle` more seconds, so a late answer is not
    typed into the prompt that follows. A late answer is returned too, so it can still be used."""
    buf, deadline = "", clock() + timeout
    while clock() < deadline:
        chunk = read_available()
        if not chunk:
            sleep(0.005)
            continue
        buf += chunk
        if _finished(buf):
            break
    if _finished(buf):
        quiet = clock() + QUIET_S  # the answer is whole: take off what comes right behind it, until the input is quiet
        while clock() < quiet:
            chunk = read_available()
            if chunk:
                buf += chunk
                quiet = clock() + QUIET_S
            else:
                sleep(0.005)
        return buf
    end = clock() + settle
    while clock() < end:  # no answer in time: it may still be coming
        chunk = read_available()
        if chunk:
            buf += chunk
        else:
            sleep(0.005)
    return buf


def _finished(buf: str) -> bool:
    """True once a whole answer has arrived: the colour and then its terminator."""
    m = _REPLY.search(buf)
    return m is not None and any(e in buf[m.end() :] for e in _END)


def _query_windows(timeout: float) -> str | None:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    h_in, h_out = k32.GetStdHandle(-10), k32.GetStdHandle(-11)
    in_mode, out_mode = wintypes.DWORD(), wintypes.DWORD()
    if not k32.GetConsoleMode(h_in, ctypes.byref(in_mode)) or not k32.GetConsoleMode(h_out, ctypes.byref(out_mode)):
        return None  # not a console (a pipe, or a terminal emulator that hides it)
    processed, line, echo, vt_in, vt_out = 0x1, 0x2, 0x4, 0x200, 0x4
    k32.SetConsoleMode(h_in, (in_mode.value & ~(processed | line | echo)) | vt_in)  # raw, and the answer arrives as VT text
    k32.SetConsoleMode(h_out, out_mode.value | vt_out)

    def read_available() -> str:
        out = ""
        while msvcrt.kbhit():
            out += msvcrt.getwch()
        return out

    try:
        sys.stdout.write(QUERY)
        sys.stdout.flush()
        buf = collect(read_available, timeout)
    finally:
        k32.SetConsoleMode(h_in, in_mode.value)
        k32.SetConsoleMode(h_out, out_mode.value)
    return buf


def _query_posix(timeout: float) -> str | None:
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    def read_available() -> str:
        out = ""
        while select.select([fd], [], [], 0)[0]:
            out += os.read(fd, 64).decode("latin-1")
        return out

    try:
        tty.setcbreak(fd)
        sys.stdout.write(QUERY)
        sys.stdout.flush()
        buf = collect(read_available, timeout)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return buf
