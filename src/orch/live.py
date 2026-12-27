"""What the shell and the one-shot live view share: how a run's events are followed, the wording of the activity row, and
the line for one tool call. No prompt_toolkit here: each front end turns the (text, colour, bold) runs into its own styles."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.text import Text

from . import events as ev
from .theme import DEMON_VERBS, DEMONS, Theme, demon_label, demon_name, one_line

FULL_WIDTH, COMPACT_WIDTH = 99, 59  # the full row, the compact one, else the minimal one. prompt_toolkit on Windows reports one column less than the window has: a 100-column window is 99
LATEST_CHARS = 32  # the newest tool call on the row; a longer one is cut
PATH_TOOLS = ("Read", "Edit", "Write", "NotebookEdit")  # their target is a file: its name is at the end
PHASE_ROLE = {"build": "builder", "review": "reviewer", "need_repair": "repair", "repair": "repair"}
PHASE_WORD = {"builder": "building", "reviewer": "reviewing", "repair": "repairing", "planner": "planning"}


@dataclass(frozen=True)
class Activity:
    """What a run is doing right now: the slot at the left of the shell's status row, and the row of the one-shot live view.
    `started` is on the same clock as the `now` it is drawn with."""

    role: str  # a key of theme.DEMONS; "" when no demon is at work, and then `phase` is shown alone
    phase: str  # e.g. "building s2"
    started: float
    step: int = 0  # step n of m (0: not known yet)
    of: int = 0
    step_id: str | None = None  # s2
    state: str = "working"  # working | stopping | needs_you
    queued: int = 0  # typed lines waiting for the run to end
    presses: int = 0  # Ctrl-C presses while stopping
    note: str = ""  # needs_you: what to do, e.g. "approve s2 · /approve"
    verb: str = ""  # what the working demon is doing ("forging"): set, the row shimmers; empty, it shows `phase`
    latest: str = ""  # the newest tool call ("Bash orch-test"), shown on a full row


# ---------- following a run ----------


@dataclass(frozen=True)
class Progress:
    """What the row shows while a run works."""

    role: str  # the working demon; "" while orch itself works (running the tests)
    word: str  # building, reviewing, ...
    step: str | None  # s2
    index: int  # 2 of
    of: int  # 3


Call = tuple[str, str]  # (role, "Edit src/a.py") of the newest tool call


def progress_for(event: ev.RunEvent, previous: Progress | None) -> Progress | None:
    """The progress after `event`; `previous` is kept when the event says nothing new."""
    order = list((event.meta.get("steps") or {}).keys())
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


def follow(event: ev.RunEvent, progress: Progress | None, call: Call | None) -> tuple[Progress | None, Call | None]:
    """The progress and the newest tool call after `event`."""
    if isinstance(event, ev.AgentActivity):
        call = (event.role, f"{event.tool} {event.target}".strip())
    elif isinstance(event, (ev.StepStarted, ev.PhaseChanged, ev.AgentFinished)):
        call = None  # that call is over
    return progress_for(event, progress) or progress, call


def activity_of(progress: Progress | None, call: Call | None, *, started: float, role: str = "", phase: str = "",
                working: bool = False, state: str = "working", queued: int = 0, presses: int = 0) -> Activity:  # fmt: skip
    """The row for what is known. `role`, `phase` and `working` are used until a step says otherwise."""
    if progress:
        role, working = progress.role, True
        phase = f"{progress.word} {progress.step}" if progress.step else progress.word
    latest = ""
    if call is not None:
        caller, latest = call
        if caller in DEMON_VERBS:
            role, working = caller, True
    p = progress
    return Activity(role, phase, started, p.index if p else 0, p.of if p else 0, p.step if p else None, state, queued, presses,
                    verb=DEMON_VERBS.get(role, "") if working else "", latest=latest)  # fmt: skip


# ---------- the activity row ----------

Run = tuple[str, str, bool]  # text, "#RRGGBB" or "" for no colour, bold


def _run(theme: Theme, text: str, attr: str, bold: bool = False) -> Run:
    return text, theme.hex(attr) if theme.color else "", bold


def _elapsed(seconds: float) -> str:
    m, s = divmod(max(0, int(seconds)), 60)
    return f"{m}:{s:02d}" if m < 60 else f"{m // 60}:{m % 60:02d}:{s:02d}"


def _latest(a: Activity, theme: Theme) -> str:
    text = one_line(a.latest)
    if theme.ascii:
        text = text.replace("…", "...")
    mark = "..." if theme.ascii else "…"
    return text if len(text) <= LATEST_CHARS else text[: LATEST_CHARS - len(mark)] + mark


def activity_runs(a: Activity, theme: Theme, now: float, reduced_motion: bool = False, width: int = FULL_WIDTH,
                  stop_hint: str = "Esc stop") -> list[Run]:  # fmt: skip
    """Full (>= 100 columns): `✧ Maxwell forging s2 · Bash orch-test · 2/3 · 1:23 · Esc stop`; compact (60 to 99):
    `✧ Maxwell forging s2 · 2/3 · 1:23`; minimal (< 60): `✧ ◆ 2/3 1:23`. The spinner frame and the glyph are in the working
    demon's colour. With no demon the row is `✧ testing s2 · 2/3 · 1:23 · Esc stop`, or `✧ ask claude · 0:05 · Esc stop`.
    `stop_hint` names the key that stops this front end."""
    who = DEMONS.get(a.role)

    def demon(text: str) -> Run:
        return _run(theme, text, who.color, True) if who else _run(theme, text, "text")

    def dim(text: str) -> Run:
        return _run(theme, text, "dim")

    def plain(text: str) -> Run:
        return _run(theme, text, "text")

    dot = f" {theme.sym('star_pending')} "
    mark = theme.sym("star_run") if reduced_motion else theme.spinner(int(now * 6))  # a steady marker, not an animation
    progress = f"{a.step}/{a.of}" if a.of else ""
    elapsed = _elapsed(now - a.started)
    queued = f"{a.queued} queued" if a.queued else ""
    if a.state == "needs_you":
        if width < COMPACT_WIDTH:
            return [_run(theme, f"{theme.sym('warn')} {a.step_id or ''}".rstrip(), "warning", True)]
        note = a.note.replace(" · /", f"{dot}/").replace(" . /", f"{dot}/")  # written in the theme of the moment the run stopped
        rest = f": {note}" if note and width >= FULL_WIDTH else f" {a.step_id or ''}".rstrip()
        return [_run(theme, f"{theme.sym('warn')} needs you" + rest, "warning", True)]
    if width < COMPACT_WIDTH:
        body = " ".join(x for x in (progress, elapsed) if x)
        head = mark
        if who:
            head = f"{mark} {theme.demon_glyph(a.role)}" if a.verb else theme.demon_glyph(a.role)
        return [demon(head), plain(f" {'stopping' if a.state == 'stopping' else body}")]
    parts = [demon(f"{mark} {demon_label(a.role)}" if who else mark)]
    if not who:
        parts.append(plain(f" {a.phase}"))
    elif a.verb:  # `forging s2` in the demon's colour with the crest gliding over it
        text = f"{a.verb} {a.step_id}" if a.step_id else a.verb
        parts.append(plain(" "))
        parts += [(piece, colour, bold) for piece, colour, bold in theme.shimmer(text, who.color, now, reduced_motion)]
        if width >= FULL_WIDTH and a.latest and a.state == "working":
            parts.append(dim(f"{dot}{_latest(a, theme)}"))
    elif width >= FULL_WIDTH:
        parts.append(plain(f" {a.phase}"))
    elif a.step_id:
        parts.append(plain(f" {a.step_id}"))
    parts += [dim(f"{dot}{extra}") for extra in (progress, elapsed) if extra]
    if a.state == "stopping":
        hint = f"stopping{dot}Ctrl-C again: " + ("stop now" if a.presses < 2 else "leave") if width >= FULL_WIDTH else "stopping"
        parts.append(_run(theme, f"{dot}{hint}", "warning"))
    elif width >= FULL_WIDTH:
        parts.append(dim(f"{dot}{stop_hint}"))
    if queued:
        parts.append(dim(f"{dot}{queued}"))
    return parts


# ---------- the line for a tool call ----------


def clip(text: str, room: int, mark: str, keep_end: bool = False) -> str:
    """`text` in at most `room` cells, cut at the end (or at the start with `keep_end`) and marked."""
    if cell_len(text) <= room:
        return text
    room -= cell_len(mark)
    if room <= 0:
        return ""
    while cell_len(text) > room:
        text = text[1:] if keep_end else text[:-1]
    return mark + text if keep_end else text + mark


class ActivityLine:
    """One tool call of a demon (or the "+N more" of a burst), drawn at the width and theme of the moment:
    `  ◆ Maxwell ▸ Edit src/a.py`, and `  ◆ Edit a.py` when the terminal is narrow. Both strings come from the agent."""

    def __init__(self, get_theme: Callable[[], Theme], role: str, tool: str, target: str, more: int) -> None:
        self.get_theme, self.role, self.tool, self.target, self.more = get_theme, role, tool, target, more

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        theme, width = self.get_theme(), options.max_width
        narrow = width < COMPACT_WIDTH
        if self.role in DEMONS:
            glyph, name, style = theme.demon_glyph(self.role), demon_name(self.role), theme.demon_style(self.role, bold=True)
        else:  # /ask: no demon
            glyph, name, style = theme.sym("star_run"), self.role, theme.style("text", True)
        line = Text(no_wrap=True)
        line.append(f"  {glyph} ", style=style)
        if not narrow:
            line.append(name, style=style)
            line.append(f" {theme.activity_arrow()} ", style=theme.style("dim"))
        mark = "..." if theme.ascii else "…"
        if self.more:
            body = f"+{self.more} more"
        else:
            tool, target = one_line(self.tool), one_line(self.target)
            if theme.ascii:
                target = target.replace("…", "...")  # the cut mark of a very long target
            is_path = tool in PATH_TOOLS
            if narrow and is_path:
                target = target.rsplit("/", 1)[-1]
            target = clip(target, width - line.cell_len - cell_len(tool) - 1, mark, keep_end=is_path)
            body = f"{tool} {target}" if target else tool
        line.append(clip(body, width - line.cell_len, mark), style=theme.style("text"))
        yield line
