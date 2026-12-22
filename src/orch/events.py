"""Typed run events. Every event carries a deep-frozen snapshot of the run's meta, so a consumer on another thread
can never see (or break) the executor's own dict.

This module imports nothing from the executor, the views or the ui. Terminal rule: every public executor call that got
past its preconditions ends with exactly one of `Stopped`, `RunFinished` or `RunCrashed`, and it is the last event.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Mapping

if TYPE_CHECKING:
    from .adapters.base import AgentStreamEvent

Meta = Mapping[str, Any]


def freeze(x: Any) -> Any:
    """dict -> MappingProxyType, list/tuple -> tuple, set -> frozenset, recursively. Scalars pass through."""
    if isinstance(x, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in x.items()})
    if isinstance(x, (list, tuple)):
        return tuple(freeze(v) for v in x)
    if isinstance(x, (set, frozenset)):
        return frozenset(freeze(v) for v in x)
    return x


def thaw(x: Any) -> Any:
    """The reverse of `freeze`: plain dicts and lists, for `json.dumps` and anything that needs to mutate."""
    if isinstance(x, Mapping):
        return {k: thaw(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [thaw(v) for v in x]
    if isinstance(x, (set, frozenset)):
        return {thaw(v) for v in x}
    return x


@dataclass(frozen=True, slots=True)
class RunEvent:
    seq: int  # per executor, strictly increasing
    run_id: str
    meta: Meta  # the whole meta, frozen, as saved when the event was emitted


@dataclass(frozen=True, slots=True)
class RunStarted(RunEvent):
    action: str  # start | resume | approve | answer


@dataclass(frozen=True, slots=True)
class StepStarted(RunEvent):
    step_id: str
    title: str
    phase: str | None  # "build" = a fresh attempt; anything else = continuing at that stored phase


@dataclass(frozen=True, slots=True)
class PhaseChanged(RunEvent):
    step_id: str
    phase: str  # exactly the stored phase, so need_repair and repair are both seen


@dataclass(frozen=True, slots=True)
class AgentCalled(RunEvent):
    step_id: str
    role: str
    entry: str  # label of the entry that served the call (after any fallback hop); the agent name after a rate-limit pause
    fallback: bool


@dataclass(frozen=True, slots=True)
class AgentFinished(RunEvent):
    step_id: str
    role: str
    tokens: int
    ok: bool
    error_kind: str | None  # ErrorKind value, None when ok


@dataclass(frozen=True, slots=True)
class StepFinished(RunEvent):
    step_id: str
    commit: str | None


@dataclass(frozen=True, slots=True)
class Stopped(RunEvent):
    outcome: str  # paused | cancelled | failed | needs_input | awaiting_approval | rejected
    step_id: str | None
    message: str


@dataclass(frozen=True, slots=True)
class RunFinished(RunEvent):
    message: str


@dataclass(frozen=True, slots=True)
class RunCrashed(RunEvent):
    """An unexpected exception left the run. An event only, not an ExecOutcome; meta is the last saved state."""

    error: str


@dataclass(frozen=True, slots=True)
class Note(RunEvent):
    """One line of the executor's log (a rate-limit pause, a fallback hop, ...), kept in order with the events. Droppable."""

    text: str
    record: bool = True  # False: shown, never written to the shell transcript (it came out of an agent's stream)


@dataclass(frozen=True, slots=True)
class Show(RunEvent):
    """Text for the screen that is not an executor log line: a plan, a reply. `private` text is shown but not recorded in the
    transcript. A `run_id_set` makes that run the shell's current one. Not droppable."""

    text: str
    private: bool = False
    run_id_set: str = ""


@dataclass(frozen=True, slots=True)
class AgentActivity(RunEvent):
    """One tool call of a working demon, seen while it works, or the summary of a burst. It carries only the tool's name and
    target, never a result or the agent's words. Both strings come from the agent: a view cleans them before showing them,
    and never records them in a transcript. The first events a full buffer discards."""

    step_id: str | None  # None while scouting or planning
    role: str  # planner | scout | builder | reviewer | repair | ask
    call_id: int  # one per agent call, to group its lines
    tool: str = ""
    target: str = ""
    quiet: bool = False  # part of a burst: shown in the status row, not given a line of its own
    more: int = 0  # > 0: the summary line "+N more" for that many quiet calls


TERMINAL = (Stopped, RunFinished, RunCrashed)
DROPPABLE = (PhaseChanged, AgentCalled, Note)  # the only events a full buffer may discard (the shell prints lines from the rest)


class EventBuffer:
    """A thread-safe, bounded hand-off from the executor thread to a UI thread. `emit` never blocks.

    When full, activity goes first (quiet calls, then the oldest line), then the oldest PhaseChanged/AgentCalled/Note; any
    other event is dropped only when the buffer holds nothing droppable. New activity never pushes out anything but older
    activity. Each event carries a full snapshot, so state-based views stay correct after a drop."""

    def __init__(self, maxlen: int = 500):
        self.maxlen = maxlen
        self.dropped = 0
        self._items: deque[RunEvent] = deque()
        self._cond = threading.Condition()

    def _to_drop(self, newcomer: RunEvent) -> int | None:
        """The queued event that makes room, or None when nothing queued may be dropped for this one."""
        kinds: list[Callable[[RunEvent], bool]] = [
            lambda e: isinstance(e, AgentActivity) and e.quiet,
            lambda e: isinstance(e, AgentActivity),
        ]
        if not isinstance(newcomer, AgentActivity):
            kinds.append(lambda e: isinstance(e, DROPPABLE))
        for matches in kinds:
            found = next((i for i, e in enumerate(self._items) if matches(e)), None)
            if found is not None:
                return found
        return None

    def emit(self, ev: RunEvent) -> None:
        with self._cond:
            if len(self._items) >= self.maxlen:
                oldest = self._to_drop(ev)
                if oldest is not None:
                    del self._items[oldest]
                elif isinstance(ev, (AgentActivity, *DROPPABLE)):
                    self.dropped += 1  # nothing droppable is queued, so the newcomer is the one to lose
                    return
                else:
                    self._items.popleft()  # only protected events are left: the oldest one goes
                self.dropped += 1
            self._items.append(ev)
            self._cond.notify_all()

    def drain(self, timeout: float | None = 0.0) -> list[RunEvent]:
        """Everything queued, oldest first. Waits up to `timeout` seconds when empty (None: forever)."""
        with self._cond:
            if not self._items and timeout != 0.0:
                self._cond.wait(timeout)
            out = list(self._items)
            self._items.clear()
            return out

    def __len__(self) -> int:
        with self._cond:
            return len(self._items)


BURST_LINES = 20  # an agent that reads a dozen files at once still gets a line for each
BURST_WINDOW_S = 2.0


class ActivityThrottle:
    """Which tool calls of one agent call get a line of their own. At normal rates all of them do. Past BURST_LINES within
    BURST_WINDOW_S the rest are marked quiet and counted; the count is reported as one "+N more" when there is room again,
    or when the call ends. Used from one thread."""

    def __init__(self, burst: int = BURST_LINES, window_s: float = BURST_WINDOW_S, clock: Callable[[], float] = time.monotonic):
        self.burst, self.window_s, self.clock = burst, window_s, clock
        self._lines: deque[float] = deque()  # when each recent line was given
        self._held = 0
        self._latest = ("", "")

    def add(self, tool: str, target: str) -> list[tuple[str, str, bool, int]]:
        """What to report for one tool call, as (tool, target, quiet, more) in order."""
        now = self.clock()
        while self._lines and now - self._lines[0] >= self.window_s:
            self._lines.popleft()
        if len(self._lines) >= self.burst:
            self._held += 1
            self._latest = (tool, target)
            return [(tool, target, True, 0)]
        summary = self.flush()
        self._lines.append(now)
        return [*summary, (tool, target, False, 0)]

    def flush(self) -> list[tuple[str, str, bool, int]]:
        """The summary of the quiet calls not yet reported, if there are any."""
        if not self._held:
            return []
        held, self._held = self._held, 0
        return [(*self._latest, False, held)]


class CallActivity:
    """The `on_event` of one agent call: its tool calls go to `report` (throttled), its notices to `notice`. The agent's
    words and its result are not passed on. `flush()` when the call has ended. Used from the thread that makes the call."""

    def __init__(self, report: Callable[[str, str, bool, int], None] | None = None, notice: Callable[[str], None] | None = None):
        self.report, self.notice = report, notice
        self.throttle = ActivityThrottle()

    def __call__(self, event: AgentStreamEvent) -> None:
        if event.kind == "tool_use" and self.report is not None:
            for item in self.throttle.add(event.tool, event.target):
                self.report(*item)
        elif event.kind == "notice" and self.notice is not None:
            self.notice(event.text)

    def flush(self) -> None:
        if self.report is not None:
            for item in self.throttle.flush():
                self.report(*item)
