"""The welcome card the shell prints once at launch: wordmark, repo, sandbox, 5h tokens, the five demons, a hint.

`welcome_card` is a pure function from a small record and the theme to a rich renderable, so snapshot tests need no terminal.
The one-shot `orch` home screen (`home.py`) is a different thing and does not change."""

from __future__ import annotations

from dataclasses import dataclass

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from ..config import ConfigError
from ..home import WORDMARK  # one wordmark for the card and the one-shot home screen
from ..theme import DEMONS, Theme
from ..view import fmt_tokens
from .state import ShellSession

CARD_WIDTH = 64
NARROW = 60  # below this many columns the card has no border
LABEL = 9  # width of the dim label column


@dataclass(frozen=True)
class WelcomeData:
    repo: str = "?"
    path: str = ""
    sandbox_off: bool = False
    tokens_5h: int = 0
    config_error: str | None = None


def welcome_data(shell: ShellSession) -> WelcomeData:
    """From the session and the cached glance. Config only: no Docker probe, no model call."""
    g = shell.glance()
    session = shell.session
    path = ""
    try:
        path = str(session.repo().path)
    except ConfigError:
        pass
    return WelcomeData(repo=g.repo, path=path, sandbox_off=g.sandbox_off, tokens_5h=g.tokens_5h, config_error=session.config_error)


def _fit(text: str, room: int, ellipsis: str = "…") -> str:
    """`text` cut from the left with an ellipsis so it fits `room` cells (the end of a path is the useful part)."""
    if room <= len(ellipsis):
        return ""
    return text if len(text) <= room else ellipsis + text[-(room - len(ellipsis)) :]


def _box(theme: Theme):
    return {"rounded": box.ROUNDED, "square": box.SQUARE, "ascii": box.ASCII}[theme.box_name()]


def welcome_card(data: WelcomeData, theme: Theme, columns: int = 100):
    narrow = columns < NARROW
    width = min(columns, CARD_WIDTH)
    inner = width - (0 if narrow else 4)  # border and one space of padding on each side
    dim, text = theme.style("dim"), theme.style("text")
    lines: list[Text] = []

    def row(label: str, value: str, style: str = text) -> None:
        t = Text()
        t.append(f"{label:<{LABEL}}", style=dim)
        t.append(_fit(value, inner - LABEL, "..." if theme.ascii else "…"), style=style)
        lines.append(t)

    mark = Text()
    mark.append(theme.demon_glyph("planner") + " ", style=theme.demon_style("planner", bold=True))
    mark.append(WORDMARK.format(dot=theme.title_dot), style=theme.demon_style("planner", bold=True))
    lines += [mark, Text("")]
    if data.config_error:
        row("config", data.config_error.splitlines()[0] if data.config_error else "", theme.style("error"))
    else:
        row("repo", f"{data.repo}  {data.path}".rstrip())
        row("sandbox", "off" if data.sandbox_off else "docker", theme.style("warning", bold=True) if data.sandbox_off else text)
        row("5h", f"{fmt_tokens(data.tokens_5h)} tokens")
    lines.append(Text(""))
    demons = Text()
    full = sum(len(d.glyph) + 1 + len(d.name) for d in DEMONS.values()) + 2 * (len(DEMONS) - 1)
    for i, (role, d) in enumerate(DEMONS.items()):
        if i:
            demons.append("  " if full <= inner else " ")
        demons.append(theme.demon_glyph(role), style=theme.demon_style(role, bold=True))
        if full <= inner:
            demons.append(" " + d.name, style=theme.demon_style(role))
    lines += [demons, Text(""), Text("/help for commands", style=dim)]
    body = Group(*lines)
    if narrow:
        return body
    return Panel(body, box=_box(theme), border_style=theme.style("line"), padding=(0, 1), width=width)
