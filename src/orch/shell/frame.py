"""A framed container for prompt_toolkit with the theme's corners (its own `Frame` has square corners only).

Everything that depends on the theme is a callable read at render time, so /theme and /ascii apply at once and the frame
follows a resized terminal (the horizontal edges are filler windows, not fixed-length strings)."""

from __future__ import annotations

from typing import Callable

from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.layout import Dimension, HSplit, VSplit, Window
from prompt_toolkit.layout.containers import AnyContainer
from prompt_toolkit.layout.controls import FormattedTextControl

from ..theme import Theme
from .toolbar import pt_style


def _fixed(get_text: Callable[[], str], style: Callable[[], str], width: int = 1) -> Window:
    return Window(FormattedTextControl(lambda: get_text()), width=width, height=1, style=style, dont_extend_width=True)


def round_frame(body: AnyContainer, get_theme: Callable[[], Theme], get_title: Callable[[], str] = lambda: "") -> HSplit:
    """`body` with a one-cell border and one cell of padding inside the sides. `get_title` is shown in the top edge."""

    def style() -> str:
        return pt_style(get_theme(), "line")

    def corner(i: int) -> Callable[[], str]:
        return lambda: get_theme().box()[i]

    def title_text() -> str:
        t = get_title()
        return f" {t} " if t else ""

    title = Window(
        FormattedTextControl(lambda: [(pt_style(get_theme(), "dim"), title_text())]),
        width=lambda: Dimension.exact(len(title_text())), height=1, dont_extend_width=True,
    )  # fmt: skip

    def edge(left: int, right: int, with_title: bool) -> VSplit:
        fill = Window(char=lambda: get_theme().box()[4], height=1, style=style)
        middle = [title, fill] if with_title else [fill]
        return VSplit([_fixed(corner(left), style), *middle, _fixed(corner(right), style)], height=1)

    def side() -> Window:
        return Window(width=1, char=lambda: get_theme().box()[5], style=style)

    pad = Window(width=1, char=" ")
    return HSplit([edge(0, 1, True), VSplit([side(), pad, body, pad, side()]), edge(2, 3, False)])
