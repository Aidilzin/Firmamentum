"""Display only: renderers for RunView (rich inline and plain), the live view for exec/run/resume, the stop panel.

Nothing here changes what the executor does. The executor calls `log(msg)` (plain view) and `on_event(event)`; the
live view builds a RunView (view.py) from the frozen snapshot each event carries, never from the executor's own dict,
and a renderer draws it.
"""

from __future__ import annotations

import re
import sys
import time
from typing import Callable

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.style import Style
from rich.text import Text

from .events import AgentActivity, Meta, RunEvent, freeze
from .live import ActivityLine, Call, Progress, activity_of, activity_runs, follow
from .runs import run_tokens
from .sandbox import OFF_WARNING
from .theme import Theme, demon_label, resolve_theme
from .view import (  # noqa: F401  (PHASE_ROLE / fmt_elapsed re-exported for older imports)
    DONE, FAILED, NEEDS, PENDING, PHASE_LABEL, PHASE_ROLE, RUNNING, RunView, StopInfo, build_run_view, fmt_elapsed,
    fmt_tokens, stop_info,
)


def is_interactive() -> bool:
    return sys.stdout.isatty()


def step_rows(meta: dict, first_entries: dict[str, str], elapsed: dict[str, float | None]) -> list[dict]:
    """One dict per step with the old live-table columns. Pure; `first_entries` maps role -> label of its first entry."""
    rv = build_run_view(meta, first_entries, elapsed)
    return [{
        "id": s.id, "title": s.title, "status": s.status, "phase": s.phase or "-" if s.status == "running" else "-",
        "role": s.role or "-", "entry": s.entry or "-", "round": s.round, "tokens": s.tokens, "elapsed": fmt_elapsed(s.elapsed),
    } for s in rv.steps]  # fmt: skip


def footer_text(meta: dict, elapsed_total: float) -> str:
    total = run_tokens(meta)[1]
    return f"total {total:,} tokens | run: {meta.get('status', '?')} | {fmt_elapsed(elapsed_total)}"


def stop_lines(status: str, step_id: str | None, message: str, meta: dict, next_cmds: list[str]) -> list[str]:
    """What happened, why, and the exact next command. Used by both the panel and the plain block."""
    return stop_text(stop_info(status, step_id, message, meta, next_cmds))


def stop_text(info: StopInfo) -> list[str]:
    lines = [f"What happened: {info.what}", f"Why: {info.why}"]
    lines += [f"Next: {n}" for n in info.next_cmds] or ["Next: (nothing to do)"]
    return lines


# ---------- renderers ----------


RUN_WORD = {  # every state has a word as well as a glyph
    "executing": "running", "done": "done", "paused": "paused", "cancelled": "stopped by you", "failed": "failed", "rejected": "rejected",
    "awaiting_approval": "needs your approval", "needs_input": "needs your answer", "planned": "planned",
}


def constellation(view: RunView, theme: Theme) -> Text:
    """`✦───✦───✧───·  step 3 of 4`: done, done, running, pending."""
    t = Text()
    sep = theme.sym("line") * 3
    for i, s in enumerate(view.steps):
        if i:
            t.append(sep, style=theme.sym_style("line"))
        if s.kind == DONE:
            t.append(theme.sym("star_done"), style=theme.sym_style("star_done"))
        elif s.kind == RUNNING:
            style = theme.demon_style(s.role, bold=True) if s.role else theme.style("text", bold=True)
            t.append(theme.sym("star_run"), style=style)
        elif s.kind == FAILED:
            t.append(theme.sym("err"), style=theme.sym_style("err"))
        elif s.kind == NEEDS:
            t.append(theme.sym("warn"), style=theme.sym_style("warn"))
        else:
            t.append(theme.sym("star_pending"), style=theme.sym_style("star_pending"))
    if view.steps:
        focus = view.steps[view.step_index - 1]
        t.append(f"  step {view.step_index} of {view.step_count}", style=theme.style("text"))
        t.append(f" {theme.dot} {RUN_WORD.get(view.status, view.status)}", style=theme.style("text", bold=True))
        t.append(f" {theme.dot} {focus.title}", style=theme.style("dim"))
    return t


def sandbox_line(view: RunView, theme: Theme) -> Text | None:
    """`sandbox: docker` (dim), or `sandbox: off (...)` in the warning colour with the warning glyph; nothing before a start."""
    if view.sandbox == "off":
        t = Text()
        t.append(theme.sym("warn") + " ", style=theme.sym_style("warn"))
        t.append(OFF_WARNING, style=theme.style("warning", bold=True))
        return t
    if view.sandbox:
        return Text(f"sandbox: {view.sandbox}", style=theme.style("dim"))
    return None


def demon_lines(view: RunView, theme: Theme) -> list[Text]:
    """`glyph Name  what it did / is doing      model · tokens|time` per demon that has run or is running."""
    out = []
    for d in view.demons:
        right = f" {theme.dot} ".join(x for x in (
            d.model, fmt_elapsed(d.elapsed) if d.running and d.elapsed is not None else fmt_tokens(d.tokens)) if x)  # fmt: skip
        t = Text()
        t.append(theme.demon_glyph(d.role) + " ", style=theme.demon_style(d.role, bold=True))
        t.append(f"{demon_label(d.role):<10}", style=theme.demon_style(d.role, bold=True))
        t.append(f"{d.text:<28}", style=theme.style("text"))
        t.append(right, style=theme.style("dim"))
        out.append(t)
    return out


def footer(view: RunView, theme: Theme) -> Text:
    return Text(
        f"total {view.tokens_total:,} tokens | run: {view.status} | {fmt_elapsed(view.elapsed_total)}",
        style=theme.style("dim"),
    )


def render_rich(view: RunView, theme: Theme, with_footer: bool = True, activity: Text | None = None) -> Group:
    parts: list = [constellation(view, theme)] if view.steps else []
    banner = sandbox_line(view, theme)
    if banner is not None:
        parts.append(banner)
    lines = demon_lines(view, theme)
    if lines:
        parts += ["", *lines] if parts else lines
    if activity is not None:
        parts.append(activity)
    if with_footer:
        parts += ["", footer(view, theme)] if parts else [footer(view, theme)]
    return Group(*parts)


def render_plain(view: RunView, theme: Theme | None = None) -> list[str]:
    """The same words as the rich renderer, as plain lines (no colour, safe for logs)."""
    theme = theme or resolve_theme()
    lines = [constellation(view, theme).plain] if view.steps else []
    banner = sandbox_line(view, theme)
    if banner is not None:
        lines.append(banner.plain)
    lines += [t.plain.rstrip() for t in demon_lines(view, theme)]
    return lines


def render_stop_panel(info: StopInfo, status: str, theme: Theme) -> Panel:
    return Panel("\n".join(stop_text(info)), title=f"Run {status}", border_style=theme.style(info.border))


def render_doctor(checks, theme: Theme) -> list[Text]:
    """One line per check: glyph, name, detail; a dim `fix:` line under every check that is not ok."""
    out = []
    width = max((len(c.name) for c in checks), default=0)
    for c in checks:
        key = {"ok": "ok", "warn": "warn", "err": "err"}[c.level]
        t = Text()
        t.append(theme.sym(key) + " ", style=theme.sym_style(key))
        t.append(f"{c.name:<{width}}  ", style=theme.style("text", bold=True))
        t.append(c.detail, style=theme.style("warning" if c.level == "warn" else "text"))
        out.append(t)
        if c.level != "ok" and c.fix:
            out.append(Text(f"    fix: {c.fix}", style=theme.style("dim")))
    return out


# ---------- log lines ----------

_LOG_RULES = [
    (re.compile(r": running builder$"), "builder", ": {} building"),
    (re.compile(r"\] reviewing$"), "reviewer", "] {} reviewing"),
    (re.compile(r"\] repair round "), "repair", "] {} round "),
]


def demonize(msg: str, seen: set[str]) -> str:
    """Executor log lines say 'running builder'; users read 'Maxwell (builder) building'. Role in brackets on first mention."""
    for rx, role, tpl in _LOG_RULES:
        if rx.search(msg):
            label = demon_label(role, first=role not in seen)
            seen.add(role)
            return rx.sub(tpl.format(label), msg)
    return msg


# ---------- views handed to the executor ----------


class PlainView:
    """Line-by-line output: log lines as they happen, nothing redrawn."""

    live = False

    def __init__(self, echo: Callable[[str], None], theme: Theme | None = None):
        self.echo = echo
        self.theme = theme or resolve_theme()
        self._seen: set[str] = set()

    def log(self, msg: str) -> None:
        self.echo(demonize(msg, self._seen))

    def on_update(self, meta: dict) -> None:
        pass

    def on_event(self, ev: RunEvent) -> None:
        pass

    def __enter__(self) -> PlainView:
        return self

    def __exit__(self, *exc) -> None:
        return None

    def show_stop(self, status: str, step_id: str | None, message: str, meta: dict, next_cmds: list[str]) -> None:
        if status == "done":
            return
        self.echo("")
        self.echo("--- STOPPED ---")
        for line in stop_lines(status, step_id, message, meta, next_cmds):
            self.echo(line)


class LiveView(PlainView):
    """rich live constellation; log lines and the demons' tool calls are printed above it.

    State is immutable values, each replaced by a single assignment: the pair `(frozen snapshot, step times)`, and
    `(progress, newest tool call)` for the activity row. rich's refresh thread draws from whatever it reads, so no lock is
    needed and no dict is shared with the executor."""

    live = True

    def __init__(self, first_entries: dict[str, str], console: Console | None = None,
                 clock: Callable[[], float] = time.monotonic, theme: Theme | None = None, reduced_motion: bool = False):  # fmt: skip
        self.theme = theme or resolve_theme()  # not super().__init__: `echo` here is a method, not an attribute
        self._seen: set[str] = set()
        self.console = console or Console()
        self.first_entries = first_entries
        self.clock = clock
        self.t0 = clock()
        self._state: tuple[Meta, dict[str, tuple[float, float | None]]] = (freeze({}), {})
        self.reduced_motion = reduced_motion
        self._doing: tuple[Progress | None, Call | None] = (None, None)
        self._closed = False  # the last frame has no activity row: nothing is at work any more
        self.refresh_per_second = 1 if reduced_motion else 6  # 6: the pace of the spinner
        self._live = Live(get_renderable=self._render, console=self.console, refresh_per_second=self.refresh_per_second,
                          transient=False)  # fmt: skip

    @property
    def meta(self) -> Meta:
        """The latest snapshot (read-only)."""
        return self._state[0]

    def echo(self, msg: str) -> None:  # type: ignore[override]
        self.console.print(Text(msg))

    def _render(self) -> Group:
        snap, times = self._state
        now = self.clock()
        elapsed = {sid: ((t[1] if t[1] is not None else now) - t[0]) for sid, t in times.items()}
        view = build_run_view(snap, self.first_entries, elapsed, elapsed_total=now - self.t0)
        return render_rich(view, self.theme, activity=self._activity_row(snap, now))

    def _activity_row(self, snap: Meta, now: float) -> Text | None:
        """The same words as the shell's status row, while a step is running. Ctrl-C is what stops a one-shot run."""
        progress, call = self._doing
        running = any(st.get("status") == "running" for st in (snap.get("steps") or {}).values())
        if self._closed or progress is None or not running:
            return None
        activity = activity_of(progress, call, started=self.t0)
        runs = activity_runs(activity, self.theme, now, self.reduced_motion, self.console.width, stop_hint="Ctrl-C stop")
        row = Text("  ", no_wrap=True, overflow="crop")
        for text, colour, bold in runs:
            row.append(text, style=Style(color=colour or None, bold=bold))
        return row

    def _apply(self, snap: Meta) -> None:
        _, old = self._state
        now = self.clock()
        times = dict(old)  # copy-on-write: a reader never sees a dict being changed
        for sid, st in (snap.get("steps") or {}).items():
            t = times.get(sid)
            if st.get("status") == "running" and t is None:
                times[sid] = (now, None)
            elif st.get("status") != "running" and t is not None and t[1] is None:
                times[sid] = (t[0], now)
        self._state = (snap, times)

    def on_event(self, ev: RunEvent) -> None:
        self._doing = follow(ev, *self._doing)
        if ev.meta:
            self._apply(ev.meta)  # already frozen; the refresh thread does the drawing
        if isinstance(ev, AgentActivity) and not ev.quiet:  # quiet: part of a burst, which "+N more" counts
            self.console.print(ActivityLine(lambda: self.theme, ev.role, ev.tool, ev.target, ev.more))

    def on_update(self, meta: dict) -> None:
        """Old entry point: takes its own frozen copy, so the caller's dict is never kept or iterated."""
        self._apply(freeze(meta))

    def __enter__(self) -> LiveView:
        self._live.start()
        return self

    def __exit__(self, *exc) -> None:
        self._closed = True
        self._live.stop()  # stop() draws the final frame

    def show_stop(self, status: str, step_id: str | None, message: str, meta: dict, next_cmds: list[str]) -> None:
        if status == "done":
            return
        info = stop_info(status, step_id, message, meta, next_cmds)
        self.console.print(render_stop_panel(info, status, self.theme))


def make_view(plain: bool, echo: Callable[[str], None], first_entries: dict[str, str], theme: Theme | None = None,
              reduced_motion: bool = False) -> PlainView:  # fmt: skip
    """Live view only on a terminal and when --plain is not given."""
    if plain or not is_interactive():
        return PlainView(echo, theme)
    return LiveView(first_entries, theme=theme, reduced_motion=reduced_motion)
