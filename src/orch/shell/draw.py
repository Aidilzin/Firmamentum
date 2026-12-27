"""What a block holds: words and what they mean, never a colour or a glyph. The theme and the width come in when it is drawn, so
`/theme`, `/ascii` and a resize restyle everything that is still in the block log. No prompt_toolkit, no terminal and no session here:
any thread may draw a block."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

from rich.table import Table
from rich.text import Text

from ..live import ActivityLine
from ..theme import Theme, demon_name, safe


@dataclass(frozen=True, slots=True)
class Words:
    """Untrusted text (possibly many lines), cleaned when it is drawn, in a palette colour when `attr` is given. A function is for
    text of orch's own that holds a glyph."""

    text: str | Callable[[Theme], str]
    attr: str | None = None
    bold: bool = False


@dataclass(frozen=True, slots=True)
class Drawn:
    """Anything else: `make(theme, width)` gives a rich renderable, or a list of them. What it closes over must never change."""

    make: Callable[[Theme, int], Any]
    chars: int = 0  # about how much text it keeps alive


def chars(item: Any) -> int:
    """About how much text an item of a body keeps alive."""
    if isinstance(item, Words):
        return len(item.text) if isinstance(item.text, str) else 0
    return len(item) if isinstance(item, str) else getattr(item, "chars", 0)


def renderables(body: Iterable[Any], theme: Theme, width: int) -> Iterator[Any]:
    """The rich renderables of a block's body. A plain `str` is untrusted text."""
    for item in body:
        if isinstance(item, str):
            yield Text(safe(item))
        elif isinstance(item, Words):
            text = item.text if isinstance(item.text, str) else item.text(theme)
            yield Text(safe(text), style=theme.style(item.attr, item.bold) if item.attr else "")
        elif isinstance(item, Drawn):
            made = item.make(theme, width)
            yield from made if isinstance(made, (list, tuple)) else (made,)
        else:
            yield item


# ---------- the bodies the shell uses ----------


def echo_body(text: str) -> tuple[Any, ...]:
    """The line you typed: a blank line, then a dim mark and the text."""

    def make(theme: Theme, width: int):
        t = Text()
        first, *more = safe(text).split("\n")  # a multi-line input: the later lines get the dim continuation mark
        t.append(theme.prompt_mark() + " ", style=theme.style("dim"))
        t.append(first, style=theme.style("text"))
        for row in more:
            t.append("\n" + theme.cont_mark() + " ", style=theme.style("dim"))
            t.append(row, style=theme.style("text"))
        return [Text(""), t]

    return (Drawn(make, len(text)),)


def replay_body(heading: str | Callable[[Theme], str], lines: list[tuple[str, str]]) -> tuple[Any, ...]:
    """An earlier session, dim: a heading, then its typed lines (with the prompt mark) and output."""

    def typed(text: str) -> Callable[[Theme], str]:
        return lambda theme: f"{theme.prompt_mark()} {text}"

    return (Words(heading, "dim"), *(Words(typed(text) if kind == "echo" else text, "dim") for kind, text in lines))


def demon_body(role: str, text: str) -> tuple[Any, ...]:
    """A demon's glyph and name in its colour, the text beside them (wrapped text hangs under the text)."""

    def make(theme: Theme, width: int):
        head = Text()
        head.append(theme.demon_glyph(role) + " ", style=theme.demon_style(role, bold=True))
        head.append(demon_name(role), style=theme.demon_style(role, bold=True))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(no_wrap=True)
        grid.add_column()
        grid.add_row(head, Text(safe(text), style=theme.style("text")))
        return grid

    return (Drawn(make, len(text)),)


def activity_body(role: str, tool: str, target: str, more: int) -> tuple[Any, ...]:
    return (Drawn(lambda theme, width: ActivityLine(lambda: theme, role, tool, target, more), len(tool) + len(target)),)
