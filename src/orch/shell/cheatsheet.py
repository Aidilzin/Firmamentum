"""The key cheat sheet that `?` prints on an empty prompt. A pure function of the theme, so the text is tested without a terminal."""

from __future__ import annotations

from rich.table import Table
from rich.text import Text

from ..theme import Theme

KEYS: list[tuple[str, str]] = [
    ("Enter", "run the line"),
    ("Ctrl+J", "add a line (a paste keeps its lines too)"),
    ("/", "list the commands; Tab completes, Up and Down move"),
    ("Up / Down", "earlier and later lines of the history"),
    ("Right", "accept the grey suggestion from the history"),
    ("Ctrl+R", "search the history; Enter accepts, Ctrl+G cancels"),
    ("Ctrl+G", "edit the line in your editor ($VISUAL or $EDITOR)"),
    ("Esc", "close the menu"),
    ("Ctrl-C", "clear the line"),
    ("Ctrl-D", "leave, on an empty line"),
    ("?", "this list, on an empty line"),
]

DURING_A_RUN: list[tuple[str, str]] = [
    ("During a run", ""),
    ("Esc", "stop the run (empty line); /stop does the same. Finished steps are kept"),
    ("Ctrl-C", "once: stop; twice: stop now; three times: leave at once"),
    ("/exit, Ctrl-D", "ask first, then stop the run and leave"),
    ("Typed lines", "some run at once, /approve and the like wait, the rest queue"),
    ("Up", "on an empty line, takes the newest queued line back"),
]


def cheat_sheet(theme: Theme, extra: list[tuple[str, str]] | None = None) -> Table:
    """Two columns, key and what it does; rich wraps the second one at the console width."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column()
    key, dim = theme.style("laplace", bold=True), theme.style("text")
    for k, what in [*KEYS, *DURING_A_RUN, *(extra or [])]:
        grid.add_row(Text(k, style=key), Text(what, style=dim))
    return grid
