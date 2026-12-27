"""Run `orch` in a real Windows pseudo-console (ConPTY) at a fixed size and look at what a person would see.

`TtyShell` starts tests/tty/launch.py (the real command, fake adapters, no Docker) with its own %LOCALAPPDATA%, sends keys, waits
for the screen to settle, and returns the screen as text (a pyte terminal emulator fed with everything the child wrote) and the
window title. It also answers the terminal-background query (OSC 11) the way Windows Terminal does, or not at all.

Every wait has a timeout; a timeout fails with the last screen printed, so a failure can be read without a rerun."""

from __future__ import annotations

import copy
import os
import re
import sys
import threading
import time
from pathlib import Path

import pyte
from winpty import PtyProcess

LAUNCH = Path(__file__).with_name("launch.py")
OSC11_QUERY = "\x1b]11;?\x1b\\"
ROWS, COLS = 30, 100
DEFAULT_WAIT = 10.0
SETTLE = 0.4  # no output for this long, and the screen is the same as before: it has settled


class Screen(pyte.Screen):
    """pyte knows only one screen: this one keeps the main screen aside while the alternate one is on, as a terminal does."""

    main = None

    def set_mode(self, *modes, **kw):
        super().set_mode(*modes, **kw)
        if kw.get("private") and 1049 in modes and self.main is None:
            self.main = (copy.deepcopy(self.buffer), copy.copy(self.cursor))
            self.erase_in_display(2)

    def reset_mode(self, *modes, **kw):
        super().reset_mode(*modes, **kw)
        if kw.get("private") and 1049 in modes and self.main is not None:
            saved, cursor = self.main
            self.main = None
            self.buffer.clear()
            self.buffer.update(saved)
            self.cursor = cursor
            self.dirty.update(range(self.lines))


class ScreenTimeout(AssertionError):
    pass


class TtyShell:
    def __init__(self, tmp_path: Path, *, size: tuple[int, int] = (ROWS, COLS), background: str | None = "rgb:0000/0000/0000",
                 env: dict[str, str] | None = None, args: list[str] | None = None, config_ui: dict | None = None, history: list[str] | None = None,
                 repo_options: dict | None = None, program: list[str] | None = None) -> None:  # fmt: skip
        from shell_helpers import make_config  # noqa: PLC0415 - tests/ is on sys.path under pytest

        self.rows, self.cols = size
        self.local = tmp_path / "local"
        self.local.mkdir(exist_ok=True)
        self.config = make_config(tmp_path, repo_options=repo_options, ui=config_ui)
        self.repo = tmp_path / "proj"
        self.background = background
        if history:
            seed_history(self.local, history)
        child_env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "ORCH_")) and k != "NO_COLOR"}
        child_env.update(LOCALAPPDATA=str(self.local), ORCH_CONFIG=str(self.config), WT_SESSION="tty-test", PYTHONUTF8="1",
                         TERM_PROGRAM="", COLORTERM="truecolor", ORCH_TTY_REAL_CLI_LOG=str(tmp_path / "real-cli.log"))  # fmt: skip
        child_env.update(env or {})
        self.screen = Screen(self.cols, self.rows)
        self._stream = pyte.Stream(self.screen)
        self._lock = threading.Lock()
        self._last_output = time.monotonic()
        self.raw = ""
        self.osc11_queries = 0
        self._pty = PtyProcess.spawn(program or [sys.executable, str(LAUNCH), *(args or [])], cwd=str(self.repo), env=child_env,
                                     dimensions=(self.rows, self.cols))  # fmt: skip
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    # ---- reading ----
    def _read(self) -> None:
        pending = ""
        while True:
            try:
                data = self._pty.read(4096)
            except (EOFError, OSError):
                return
            if not data:
                if not self._pty.isalive():
                    return
                continue
            with self._lock:
                self.raw += data
                self._stream.feed(data)
                self._last_output = time.monotonic()
            pending = (pending + data)[-64:]
            while OSC11_QUERY in pending:
                pending = pending.split(OSC11_QUERY, 1)[1]
                self.osc11_queries += 1
                if self.background:  # a terminal that answers; None is one that does not
                    self._pty.write(f"\x1b]11;{self.background}\x07")

    def lines(self) -> list[str]:
        with self._lock:
            return [line.rstrip() for line in self.screen.display]

    def text(self) -> str:
        """The visible screen, trailing blank lines dropped."""
        return "\n".join(self.lines()).rstrip("\n")

    @property
    def title(self) -> str:
        with self._lock:
            return self.screen.title

    # ---- waiting ----
    def _fail(self, what: str, timeout: float) -> ScreenTimeout:
        return ScreenTimeout(f"{what} (waited {timeout:.0f}s). The screen at that moment:\n{self.text()}\n--- title: {self.title!r}")

    def wait_for(self, needle: str | re.Pattern, timeout: float = DEFAULT_WAIT) -> str:
        """Wait until `needle` is on the screen; return the screen."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self.text()
            if (needle.search(text) if isinstance(needle, re.Pattern) else needle in text):
                return text
            time.sleep(0.05)
        raise self._fail(f"never saw {needle!r}", timeout)

    def settle(self, timeout: float = DEFAULT_WAIT) -> str:
        """Wait until nothing has been written for SETTLE seconds; return the screen."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                quiet = time.monotonic() - self._last_output
            if quiet >= SETTLE:
                return self.text()
            time.sleep(0.05)
        raise self._fail("the screen never settled", timeout)

    def wait_for_prompt(self, timeout: float = DEFAULT_WAIT) -> str:
        self.wait_for("type / for commands", timeout)
        return self.settle(timeout)

    # ---- sending ----
    def send(self, keys: str) -> None:
        with self._lock:
            self._last_output = time.monotonic()  # a key was just sent: the screen has not settled until the app has answered it
        self._pty.write(keys)

    def type(self, text: str, per_key: float = 0.02) -> None:
        for ch in text:
            self.send(ch)
            time.sleep(per_key)

    def resize(self, rows: int, cols: int) -> None:
        """Resize the pseudo-console and the emulator. pyte does not re-wrap what is on the screen the way Windows Terminal does, so
        the stale wrapped rows of a real resize cannot be seen here; what this shows is what orch draws after the resize."""
        self._pty.setwinsize(rows, cols)
        with self._lock:
            self.screen.resize(rows, cols)
            self.rows, self.cols = rows, cols
            self._last_output = time.monotonic()

    def alive(self) -> bool:
        return self._pty.isalive()

    def wait_exit(self, timeout: float = DEFAULT_WAIT) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._pty.isalive():
                return self._pty.exitstatus or 0
            time.sleep(0.05)
        raise self._fail("orch did not exit", timeout)

    def close(self) -> None:
        try:
            if self._pty.isalive():
                self._pty.terminate(force=True)
        except Exception:  # noqa: BLE001 - cleanup only
            pass


def seed_history(self, *lines: str) -> None:
        """Put lines in the shell's history file (oldest first) before it starts reading it; call before `start`-ing, via `history=`."""


def seed_history(local: Path, lines: list[str]) -> None:
    path = local / "orch" / "shell_history"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        for line in lines:
            f.write(b"\n# seeded\n" + b"".join(("+" + part + "\n").encode("utf-8") for part in line.split("\n")))
