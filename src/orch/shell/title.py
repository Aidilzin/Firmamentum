"""The terminal tab title: repo and run state. Pure text; `ShellConsole.set_title` writes it (and only when it changed)."""

from __future__ import annotations

from dataclasses import dataclass

from ..theme import Theme
from .console import safe

IDLE, WORKING, NEEDS_YOU, STOPPING = "idle", "working", "needs_you", "stopping"


@dataclass(frozen=True)
class TitleState:
    kind: str = IDLE
    role: str | None = None  # the working demon, for its glyph
    step: int = 0  # step n of m
    of: int = 0
    label: str = ""  # a job with no demon and no steps: "merge", "ask claude"


def title_state(shell) -> TitleState:
    """The state the tab shows now: working (the demon and step n of m), stopping, or idle."""
    a = shell.shown_activity
    if a is None:
        return TitleState()
    if a.state == "needs_you":
        return TitleState(NEEDS_YOU)
    if a.state == "stopping":
        return TitleState(STOPPING)
    return TitleState(WORKING, a.role, a.step, a.of, "" if a.role or a.of else a.phase)


def title_text(repo: str, state: TitleState | None, theme: Theme) -> str:
    """`orch · practice`, `◆ 2/3 · orch · practice`, `merge · orch · practice`, `! needs you · orch · practice`, `stopping · orch · practice`.
    Control characters (a repo name is typed by a person) are made visible, so a title can never carry an escape."""
    state = state or TitleState()
    dot = f" {theme.title_dot} "
    base = f"orch{dot}{repo}"
    if state.kind == WORKING:
        glyph = f"{theme.demon_glyph(state.role)} " if state.role else ""
        progress = f"{state.step}/{state.of}{dot}" if state.of else ""
        label = f"{state.label}{dot}" if state.label else ""
        return safe(f"{glyph}{progress}{label}{base}")
    if state.kind == NEEDS_YOU:
        return safe(f"{theme.sym('warn')} needs you{dot}{base}")
    if state.kind == STOPPING:
        return safe(f"stopping{dot}{base}")
    return safe(base)
