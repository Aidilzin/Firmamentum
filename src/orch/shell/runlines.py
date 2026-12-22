"""Pure: what a run event or a finished job says in the shell. No printing, no threads, no prompt_toolkit.

`event_lines` turns an event into `Line`s; `activity_for` says what the status row shows while it works. The controller prints the
lines on the main thread (`ShellConsole`), so this module only decides the words."""

from __future__ import annotations

from dataclasses import dataclass

from .. import events as ev
from ..live import Progress, progress_for  # noqa: F401  (progress_for re-exported)
from ..ui import demonize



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
