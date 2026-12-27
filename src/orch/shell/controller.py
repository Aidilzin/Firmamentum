"""The run controller: one background job at a time, driven from the shell's main thread.

* **The worker writes to exactly one place**, the job's `EventBuffer`. It never prints and never touches prompt_toolkit. Its
  executor's `on_event` is `buf.emit` and its log lines become `Note` events in the same buffer, so everything keeps one order.
* **The main thread pumps.** `pump()` drains the buffer (never waiting), prints what the events say through `ShellConsole`, keeps
  `latest` (the last frozen snapshot) and `shell.activity` for the status row, and when the worker has ended it prints the job's
  result and goes idle. The result is stored by the worker in one assignment *before* the "ended" flag is set, so every event is
  drained before the result is shown.
* **Stopping** is a cancel token (`Executor.cancel()` for runs), then `stop_now()`, never a signal to a thread.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import events as ev
from .. import gitproc
from ..events import CallActivity, EventBuffer
from ..live import Activity, Progress, activity_of, follow
from .runlines import Line, event_lines

Done = Callable[[Any], None]


class JobContext:
    """What a job's work function gets (it runs on the worker thread)."""

    def __init__(self, buf: EventBuffer, cancel: threading.Event) -> None:
        self.buf, self.cancel = buf, cancel
        self.executor = None  # set by `attach` for a job that drives an executor
        self._seq = 0
        self._calls = 0

    def on_event(self, event: ev.RunEvent) -> None:
        self.buf.emit(event)

    def log(self, message: str) -> None:
        """A line for the screen, kept in order with the events (droppable when the buffer is full)."""
        self._seq += 1
        self.buf.emit(ev.Note(-self._seq, "", {}, message))

    def notice(self, message: str) -> None:
        """Like `log`, for text from an agent's stream: shown, never written to the transcript."""
        self._seq += 1
        self.buf.emit(ev.Note(-self._seq, "", {}, message, record=False))

    def activity(self, role: str, run_id: str) -> CallActivity:
        """The `on_event` of a call the executor does not make (scouting, planning, /ask). Its `call_id` is negative, so it
        never equals one of the executor's."""
        self._calls += 1
        call_id = -self._calls

        def report(tool: str, target: str, quiet: bool, more: int) -> None:
            self._seq += 1
            self.buf.emit(ev.AgentActivity(-self._seq, run_id, {}, None, role, call_id, tool, target, quiet, more))

        return CallActivity(report, self.notice)

    def show(self, text: str, *, private: bool = False, run_id: str = "") -> None:
        """Text for the screen (a plan, a reply), in order with the events. `run_id` makes that run the shell's current one."""
        self._seq += 1
        self.buf.emit(ev.Show(-self._seq, run_id, {}, text, private, run_id))

    def attach(self, executor) -> None:
        """The executor of this job: `cancel` and `interrupt` act on it."""
        self.executor = executor


@dataclass
class Job:
    label: str  # run, plan, exec, resume, approve, answer, reject, merge, ask, sandbox test
    work: Callable[[JobContext], Any]  # runs on the worker thread; the return value goes to `done`
    done: Done | None = None  # runs on the main thread with the work's return value
    run_id: str | None = None
    title: str = ""  # for a call with no demon: what the status row says ("ask claude")


NO_DEMON_JOBS = ("merge", "sandbox test")  # orch does these itself: no demon is at work


class BusyError(RuntimeError):
    pass


@dataclass
class RunController:
    """Owned by the main thread. `console` is a ShellConsole; `shell` a ShellSession (its `activity` is set while a job works)."""

    console: Any
    shell: Any
    clock: Callable[[], float] = time.monotonic
    buf_size: int = 500
    job: Job | None = None
    latest: Any = None  # the last frozen snapshot of the run's meta (main thread only)
    progress: Progress | None = None
    latest_call: tuple[str, str] | None = None  # (role, "Edit src/a.py") of the newest tool call
    stopped_by_you: bool = False  # the last job ended because you stopped it
    presses: int = 0
    last_error: BaseException | None = None
    _ctx: JobContext | None = field(default=None, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)
    _ended: threading.Event = field(default_factory=threading.Event, repr=False)
    _result: tuple[Any, BaseException | None] | None = field(default=None, repr=False)
    _seen: set[str] = field(default_factory=set, repr=False)
    _started_at: float = 0.0
    _initial_role: str = "builder"
    serial: int = 0  # counts the jobs started; lets the loop say a thing once per job
    queue: list[str] = field(default_factory=list)  # typed lines waiting for the job to end

    # ---- state ----
    @property
    def active(self) -> bool:
        return self.job is not None

    @property
    def stopping(self) -> bool:
        return self.active and self.presses > 0

    # ---- start ----
    def start(self, job: Job) -> None:
        if self.job is not None:
            raise BusyError("a run is active: /status shows it, /stop stops it.")
        self.job, self.latest, self.progress, self.presses = job, None, None, 0
        self.latest_call = None
        self.shell.pause = None
        self.serial += 1
        self.stopped_by_you, self.last_error = False, None
        self._seen = set()
        self._ended = threading.Event()
        self._result = None
        self._started_at = self.clock()
        self._ctx = JobContext(EventBuffer(self.buf_size), threading.Event())
        if job.run_id:
            self.shell.run_id = job.run_id
        self._initial_role = "planner" if job.label in ("plan", "run") else "builder"
        self._refresh_activity()
        self._thread = threading.Thread(target=self._work, args=(job, self._ctx), name=f"orch-{job.label}", daemon=True)
        self._thread.start()

    def _work(self, job: Job, ctx: JobContext) -> None:
        try:
            outcome: tuple[Any, BaseException | None] = (job.work(ctx), None)
        except BaseException as e:  # noqa: BLE001 - the worker must always end
            outcome = (None, e)
        self._result = outcome  # one assignment, then the flag: the main thread sees both or neither
        self._ended.set()

    # ---- the main thread's tick ----
    def pump(self) -> int:
        """Print what the worker produced since the last call; finish the job when it has ended. Returns the lines printed."""
        if self.job is None or self._ctx is None:
            return 0
        ended = self._ended.is_set()  # read first: anything emitted before the flag is in the buffer by now
        printed = 0
        for event in self._ctx.buf.drain(0):
            printed += self._apply(event)
        if ended:
            self._finish()
            printed += 1
        return printed

    def _apply(self, event: ev.RunEvent) -> int:
        if isinstance(event, ev.Show) and event.run_id_set:
            self.shell.run_id = event.run_id_set
        if event.meta:
            self.latest = event.meta
        progress, call = follow(event, self.progress, self.latest_call)
        if (progress, call) != (self.progress, self.latest_call):
            self.progress, self.latest_call = progress, call
            self._refresh_activity()
        lines = event_lines(event, self._seen)
        for line in lines:
            self._print(line)
        return len(lines)

    def _refresh_activity(self) -> None:
        """What the status row shows, rebuilt whenever the progress, the stop state or the queue changes."""
        if self.job is None:
            self.shell.activity = None
            return
        if self.job.title or self.job.label in NO_DEMON_JOBS:  # one call with no demon, or orch's own work
            role, phase = "", self.job.title or self.job.label
        else:
            role, phase = self._initial_role, self.job.label
        self.shell.activity = activity_of(
            self.progress, self.latest_call, started=self._started_at, role=role, phase=phase,
            working=self.job.label in ("plan", "run"),  # a demon is at work from the start: its verb is shown
            state="stopping" if self.presses else "working", queued=len(self.queue), presses=self.presses,
        )  # fmt: skip

    def _print(self, line: Line) -> None:
        if line.kind == "demon" and line.role:
            self.console.demon(line.role, line.text)
        elif line.kind == "activity":
            self.console.activity(line.role, line.tool, line.target, line.more, run_id=line.run_id, call_id=line.call_id)
        elif not line.record:
            self.console.aside(line.text, line.attr)
        elif line.kind == "private":
            with self.console.private("[text not recorded]"):
                self.console.line(line.text)
        else:
            self.console.line(line.text, line.attr)

    def _finish(self) -> None:
        job, result = self.job, self._result
        self.job, self._ctx, self._thread = None, None, None
        self.shell.activity = None
        self.shell.invalidate()  # the row's run status and tokens are from before the job ended
        self.presses = 0
        value, error = result if result is not None else (None, None)
        if isinstance(error, gitproc.GitStopped):
            self.console.line(f"{job.label} stopped by you: {error}", "warning")
        elif error is not None:
            self.last_error = error
            self.console.error(f"{job.label} stopped on an internal error: {error!r}")
        elif job.done is not None:
            job.done(value)

    def pause(self, status: str, step: str | None) -> None:
        """A job ended and the run waits for you: the status row and the tab title say so until the run's state changes, and the
        terminal rings once (not on redraws)."""
        word, command = ("approve", "/approve") if status == "awaiting_approval" else ("answer", "/answer")
        what = f"{word} {step}" if step else word
        role = self.progress.role if self.progress else self._initial_role
        self.shell.pause = Activity(role, "needs you", self.clock(), step=0, of=0, step_id=step, state="needs_you", note=f"{what} {self._dot()} {command}")
        self.shell.pause_run = self.shell.run_id
        self.console.bell()

    def _dot(self) -> str:
        return self.console.theme.sym("star_pending")

    # ---- waiting and stopping ----
    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the worker to end (it may still need a `pump()` to be shown). True when it has ended."""
        return self._ended.wait(timeout) if self.job is not None else True

    def cancel(self) -> bool:
        """Ask the job to stop (Esc, /stop, first Ctrl-C). False when nothing is running."""
        if self._ctx is None:
            return False
        self.stopped_by_you = True
        self._refresh_activity()
        self._ctx.cancel.set()
        gitproc.hurry()
        if self._ctx.executor is not None:
            self._ctx.executor.cancel()
        return True

    def stop_now(self) -> bool:
        """The second press: cancel and, for an executor, stop at the next safe point."""
        if not self.cancel():
            return False
        if self._ctx is not None and self._ctx.executor is not None:
            self._ctx.executor.stop_now()  # from this thread it only sets the event; the worker's own poll does the rest
        return True

    def abandon(self) -> None:
        """The shell leaves at once (the third Ctrl-C of the full-screen shell). The only method another thread may call, with
        `wait`: it sets the job's cancel flags and changes nothing of the controller's own, even when its thread is stuck."""
        ctx = self._ctx
        if ctx is None:
            return
        ctx.cancel.set()
        gitproc.hurry()
        if ctx.executor is not None:
            ctx.executor.cancel()
            ctx.executor.stop_now()

    def enqueue(self, text: str) -> int:
        """A line typed while the job works: it runs, with its own question, when the job has ended. Returns its place."""
        self.queue.append(text)
        self._refresh_activity()
        return len(self.queue)

    def pop_last(self) -> str | None:
        """Up on an empty line: take the newest queued line back into the box."""
        if not self.queue:
            return None
        text = self.queue.pop()
        self._refresh_activity()
        return text

    @property
    def drain_ready(self) -> bool:
        """Lines are waiting, nothing works, and you did not stop the last job."""
        return bool(self.queue) and not self.active and not self.stopped_by_you

    def stop(self) -> bool:
        """Esc or /stop: the same as a first Ctrl-C. False when nothing is running."""
        if not self.active:
            return False
        if self.presses == 0:
            self.presses = 1
            self.cancel()
            self._refresh_activity()
        return True

    def press(self) -> int:
        """One Ctrl-C with an empty box during a job; returns how many presses there have been (the caller leaves at 3)."""
        if not self.active:
            return 0
        self.presses += 1
        self.cancel() if self.presses == 1 else self.stop_now()
        self._refresh_activity()
        return self.presses
