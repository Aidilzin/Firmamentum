"""The shell loop on a thread of its own, so that the screen answers while the loop works (full-screen mode only).

Two sides, and every method belongs to one of them:
* **The loop thread** runs `ShellLoop` as inline mode does. Its box is a `RemoteBox`: `read` waits for messages instead of keys, and
  pumps the job meanwhile. It alone touches the Session, the ShellSession, the controller and the transcript.
* **The screen thread** owns the terminal. It sees the loop only through `view`, one frozen record that is replaced whole, and
  through the block log; it talks to it only with `post`.

An answer carries the number of its question. Whatever was typed before the question was on the screen can never answer it."""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .. import gitproc
from ..adapters import process
from .state import BoxState, ShellSession
from .types import LeaveNow

TICK_S = 0.1  # how often a running job is pumped, and the sign of life
SILENT_S = 2.0  # no sign of life for this long, and no command that explains it: the loop is stuck


# ---- what the screen sends ----


@dataclass(frozen=True)
class Line:
    text: str


@dataclass(frozen=True)
class Answer:
    question: int  # `Prompt.id`
    text: str | None  # None: Ctrl-C or Ctrl-D, which is No


@dataclass(frozen=True)
class Key:
    name: str  # stop (Esc), press (Ctrl-C), pull_back (Up), end (Ctrl-D), sheet (?)


@dataclass(frozen=True)
class Say:
    text: str  # a warning of the box itself (the editor could not start)


@dataclass(frozen=True)
class Stray:
    text: str  # what a library printed while the screen was orch's


@dataclass(frozen=True)
class Requeue:
    text: str  # a pulled-back line that found the box in use


# ---- what the loop shows ----


@dataclass(frozen=True)
class Prompt:
    """The line the loop waits for."""

    id: int
    mark: str | None = None
    title: str = ""
    plain: bool = False  # a question: the screen may only send an `Answer` with this id


@dataclass(frozen=True)
class Busy:
    """The loop runs something and reads no messages until it is done."""

    text: str  # "running /doctor"
    since: float


@dataclass(frozen=True)
class View:
    box: BoxState
    prompt: Prompt | None = None
    busy: Busy | None = None
    job: int = 0  # the number of the current or last job
    taken: int = 0  # how many lines the loop has read


class RemoteBox:
    """What `ShellLoop` takes for its input box. Loop thread only, except the part that is marked."""

    # The screen thread may use `view`, `beat`, `post`, `box_state` and `cut_short`.
    """"""

    def __init__(self, shell: ShellSession, clock: Callable[[], float] = time.monotonic, wake: Callable[[], None] = lambda: None) -> None:
        self.shell, self.clock, self.wake = shell, clock, wake
        self.console: Any = None
        self.pump: Callable[[], object] | None = None
        self.notify: Callable[[str], None] = lambda text: None
        self.show_sheet: Callable[[], None] = lambda: None
        self.on_stop: Callable[[], object] = lambda: None
        self.on_interrupt: Callable[[], int] = lambda: 0
        self.pull_back: Callable[[], str | None] = lambda: None
        self.drain_ready: Callable[[], bool] = lambda: False
        self.give_back: Callable[[str], None] = lambda text: None  # a pulled-back line, for the screen
        self._mail: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._early: deque[str] = deque()  # lines that came while a question was open
        self._id = 0
        self._busy: Busy | None = Busy("starting", clock())
        self._prompt: Prompt | None = None
        self._cut = False
        self._taken = 0
        self.beat = clock()  # when the loop last gave a sign of life
        self.view = View(shell.box_state(), busy=self._busy)

    # ---- for the screen thread ----
    def post(self, message: Any) -> None:
        self._mail.put(message)

    def box_state(self) -> BoxState:
        return self.view.box

    def cut_short(self) -> None:
        """The screen ended the child of the command that runs; `read` says so when the command is done."""
        self._cut = True

    # ---- the loop's side ----
    def started(self, text: str) -> None:
        """A line starts to run, or is done when `text` is empty (`ShellLoop.on_line`)."""
        words = text.split()
        self.beat = self.clock()
        if not words:
            self._busy = None
            self._publish()
        else:
            self._work(f"running {words[0]}" if words[0].startswith("/") else "running your line")

    def _work(self, text: str) -> None:
        self._busy = Busy(text, self.clock())
        self._publish()

    def _publish(self) -> None:
        c = self.shell.controller
        new = View(self.shell.box_state(), self._prompt, self._busy, c.serial if c is not None else 0, self._taken)
        if new != self.view or new.box.config is not self.view.box.config:
            self.view = new  # one assignment: the screen sees the old record or the new one
            self.wake()

    def _tick(self) -> None:
        self.beat = self.clock()
        if self.pump is not None:
            self.pump()
        self._publish()

    def read(self, mark: str | None = None, *, title: str = "", plain: bool = False) -> str:
        """As `InputBox.read`: the line, or KeyboardInterrupt, or EOFError (Ctrl-D). While it waits, the job is pumped."""
        outer, self._busy = self._busy, None  # inside a command that asks something: it goes on after the answer
        self._id += 1
        self._prompt = Prompt(self._id, mark, title, plain)
        if self._cut:
            self._cut = False
            self.console.line("interrupted", "warning")
        try:
            return self._wait(self._prompt)
        except EOFError:
            outer = Busy("leaving", self.clock())
            raise
        finally:
            self._prompt, self._busy = None, outer
            self._publish()

    def _wait(self, prompt: Prompt) -> str:
        while True:
            self._tick()
            if not prompt.plain:
                if self.drain_ready():
                    return ""  # the job ended with lines queued: the loop runs them
                if self._early:
                    self._taken += 1
                    return self._early.popleft()
            try:
                message = self._mail.get(timeout=TICK_S)
            except queue.Empty:
                continue
            if isinstance(message, Line):
                if not prompt.plain:
                    self._taken += 1
                    return message.text
                self._early.append(message.text)  # typed before the question was seen: it stays a line
            elif isinstance(message, Answer):
                if message.question == prompt.id:
                    if message.text is None:
                        raise KeyboardInterrupt
                    return message.text
            elif isinstance(message, Say):
                self.notify(message.text)
            elif isinstance(message, Stray):
                self.console.aside(message.text, "dim")
            elif isinstance(message, Requeue):
                self.shell.controller.enqueue(message.text)
            elif isinstance(message, Key):
                self._key(message.name, prompt)

    def _key(self, name: str, prompt: Prompt) -> None:
        if name == "stop":
            self.on_stop()
        elif name == "press":
            if self.on_interrupt() >= 3:
                raise LeaveNow
        elif name == "sheet":
            self.show_sheet()
        elif name == "pull_back":
            text = self.pull_back()
            if text is not None:
                self.give_back(text)
        elif name == "end":
            if prompt.plain:  # pressed just before the question came up: No is the safe reading
                raise KeyboardInterrupt
            raise EOFError

    def after_job(self) -> None:
        """Nothing to repaint: the screen draws what it needs."""

    def close(self) -> None:
        self._work("leaving")


class LoopThread:
    """Runs `work` (the shell loop) on its own thread. For the screen thread."""

    def __init__(self, box: RemoteBox, work: Callable[[], int], on_end: Callable[[], None] = lambda: None) -> None:
        self.box = box
        self._work, self._on_end = work, on_end
        self.code: int | None = None
        self.error: BaseException | None = None
        self.ended = threading.Event()
        self._thread = threading.Thread(target=self._run, name="orch-loop", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        try:
            self.code = self._work()
        except BaseException as e:  # noqa: BLE001 - raised again by the main thread, once the terminal is back
            self.error = e
        finally:
            self.ended.set()
            self._on_end()

    def stuck_for(self, now: float) -> float | None:
        """Seconds without a sign of life, when that is too long and no command explains it; else None."""
        silent = now - self.box.beat
        return silent if silent >= SILENT_S and self.box.view.busy is None and not self.ended.is_set() else None

    def end_command(self) -> None:
        """Ctrl-C while the loop runs a command and no job works: the children the command waits for are ended. (A thread cannot be
        interrupted; inline mode gets a KeyboardInterrupt here.) Returns at once."""

        def end() -> None:
            if process.live_count():
                self.box.cut_short()
                process.kill_all_live()

        gitproc.hurry()
        threading.Thread(target=end, name="orch-interrupt", daemon=True).start()
