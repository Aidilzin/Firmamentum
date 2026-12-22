"""Pure: what a run event or a finished job says in the shell. No printing, no threads, no prompt_toolkit.

`event_lines` turns an event into `Line`s; `activity_for` says what the status row shows while it works. The controller prints the
lines on the main thread (`ShellConsole`), so this module only decides the words."""

from __future__ import annotations

from dataclasses import dataclass

from .. import events as ev
from ..ui import demonize

PHASE_ROLE = {"build": "builder", "review": "reviewer", "need_repair": "repair", "repair": "repair"}
PHASE_WORD = {"builder": "building", "reviewer": "reviewing", "repair": "repairing", "planner": "planning"}


@dataclass(frozen=True)
class Line:
    kind: str  # line | demon | private (shown, not recorded) | activity (a tool call)
    text: str
    attr: str | None = None  # a palette attribute for a `line`
    role: str | None = None  # the demon of a `demon` line
    record: bool = True  # False: a `line` the transcript never gets
    tool: str = ""  # `activity`: the tool and its target, both from the agent
    target: str = ""
    more: int = 0  # > 0: the summary of a burst
    run_id: str | None = None
    call_id: int | None = None


@dataclass(frozen=True)
class Progress:
    """What the status row shows while a run works."""

    role: str  # the working demon; "" while orch itself works (running the tests)
    word: str  # building, reviewing, ...
    step: str | None  # s2
    index: int  # 2 of
    of: int  # 3


def _order(meta) -> list[str]:
    return list((meta.get("steps") or {}).keys())


def progress_for(event: ev.RunEvent, previous: Progress | None) -> Progress | None:
    """The progress after `event`; `previous` is kept when the event says nothing new."""
    order = _order(event.meta)
    if isinstance(event, ev.StepStarted):
        idx = order.index(event.step_id) + 1 if event.step_id in order else 0
        if event.phase == "tests":  # resumed straight at the tests: orch runs them, no demon is at work
            return Progress("", "testing", event.step_id, idx, len(order))
        return Progress("builder", "building", event.step_id, idx, len(order))
    if isinstance(event, ev.PhaseChanged):
        idx = order.index(event.step_id) + 1 if event.step_id in order else (previous.index if previous else 0)
        if event.phase == "tests":
            return Progress("", "testing", event.step_id, idx, len(order))
        role, word = (previous.role, previous.word) if previous else ("builder", "building")  # checks and commit say nothing new
        if event.phase in PHASE_ROLE:
            role = PHASE_ROLE[event.phase]
            word = PHASE_WORD[role]
        return Progress(role, word, event.step_id, idx, len(order))
    if isinstance(event, ev.AgentCalled) and previous is not None:
        return Progress(event.role if event.role in PHASE_WORD else previous.role, PHASE_WORD.get(event.role, previous.word), previous.step, previous.index, previous.of)
    return previous


def event_lines(event: ev.RunEvent, seen: set[str]) -> list[Line]:
    """The lines an event adds to the screen. `seen` is the set of demons already named (the first mention shows the role)."""
    if isinstance(event, ev.AgentActivity):
        if event.quiet:  # part of a burst: the status row shows it, and "+N more" counts it
            return []
        return [Line("activity", "", role=event.role, record=False, tool=event.tool, target=event.target, more=event.more,
                     run_id=event.run_id or None, call_id=event.call_id)]  # fmt: skip
    if isinstance(event, ev.Note):
        return [Line("line", demonize(event.text, seen), "dim", record=event.record)]
    if isinstance(event, ev.Show):
        return [Line("private" if event.private else "line", event.text)] if event.text else []
    if isinstance(event, ev.StepStarted):
        resumed = f" (continuing at {event.phase})" if event.phase and event.phase != "build" else ""
        return [Line("line", f"{event.step_id}: {event.title}{resumed}", "dim")]
    if isinstance(event, ev.AgentFinished) and not event.ok:
        return [Line("line", f"{event.step_id}: the {event.role} call failed ({event.error_kind or 'error'})", "warning")]
    if isinstance(event, ev.StepFinished):
        return [Line("line", f"{event.step_id}: done" + (f", committed {event.commit[:8]}" if event.commit else ""), "success")]
    return []


def result_text(status: str, step_id: str | None, message: str) -> str:
    """`done` alone when the whole run finished; otherwise status, the step (if any) and the message (the one-shot `Result:` line)."""
    if status == "done" and not step_id:
        return "done"
    return status + (f" ({step_id})" if step_id else "") + (f": {message}" if message else "")
