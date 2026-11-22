"""The slash menu: which completions to list and in what order, and how a list of them is drawn.

Pure functions, so the look is tested without a terminal. The input box owns the state (which row is highlighted) and the keys."""

from __future__ import annotations

from typing import Sequence

from prompt_toolkit.completion import Completion

from ..theme import Theme
from .registry import REGISTRY
from .toolbar import Fragments, pt_style

MENU_ROWS = 8  # most rows the menu shows; one of them says how many more there are
NARROW = 60  # below this many columns the one-line descriptions are left out
CAREFUL = ("clean",)  # read-only commands come first in the menu; these (and everything that runs a model) come after


def _rank(completion: Completion) -> int:
    spec = REGISTRY.get(completion.text.lstrip("/").lower())
    return 1 if spec is None or spec.kind == "run" or spec.name in CAREFUL else 0


def order_names(completions: Sequence[Completion], typed: str) -> list[Completion]:
    """A menu of command names: the exact match first (so `/run` never lands on `/runs`), then the commands that only
    read, then the ones that spend quota or remove something, each group in table order. So `/st` highlights `/status`, not `/stop`."""
    return sorted(completions, key=lambda c: (c.text.lower() != typed.lower(), _rank(c)))


def menu_rows(completions: Sequence[Completion], selected: int | None, width: int, theme: Theme, max_rows: int = MENU_ROWS) -> list[Fragments]:
    """One list of fragments per row. The highlighted row has a `›` (`>` in ASCII) and a bold name: no reverse video and no
    background, so it reads the same without colour. When the list is cut, the last row says `… N more`."""
    dim, text = pt_style(theme, "dim"), pt_style(theme, "text")
    hot = pt_style(theme, "laplace", bold=True)
    total = len(completions)
    shown = total if total <= max_rows else max_rows - 1
    start = 0 if selected is None or selected < shown else selected - shown + 1
    items = list(completions[start : start + shown])
    name_w = max((len(c.text) for c in items), default=0) + 2
    mark = theme.prompt_mark()
    rows: list[Fragments] = []
    for i, c in enumerate(items, start):
        on = i == selected
        row: Fragments = [("", "  "), (hot if on else dim, mark + " " if on else "  "), (hot if on else text, f"{c.text:<{name_w}}")]
        if width >= NARROW and c.display_meta_text:
            row.append((dim, c.display_meta_text))
        rows.append(_clip(row, width))
    if total > shown:
        more = total - shown
        rows.append(_clip([("", "    "), (dim, f"{'...' if theme.ascii else '…'} {more} more")], width))
    return rows


def _clip(row: Fragments, width: int) -> Fragments:
    out: Fragments = []
    for style, t in row:
        if width <= 0:
            break
        out.append((style, t[:width]))
        width -= len(t)
    return out


def as_fragments(rows: list[Fragments]) -> Fragments:
    out: Fragments = []
    for i, row in enumerate(rows):
        if i:
            out.append(("", "\n"))
        out += row
    return out
