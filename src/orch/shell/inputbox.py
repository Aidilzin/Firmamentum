"""The bordered input box at the bottom of the shell: one inline prompt_toolkit Application per line read.

Not a `PromptSession`: the layout is a rounded frame around the buffer with the status row under it. The application is
inline (`full_screen=False`) and erases itself on exit, so scrollback only ever holds what the loop prints: the echoed line
and the command's output. `read` behaves like `PromptSession.prompt`: it returns the line, or raises KeyboardInterrupt (Ctrl-C)
or EOFError (Ctrl-D on an empty line).

Everything that depends on the theme is read on every render, so /theme and /ascii apply at once."""

from __future__ import annotations

import time
from typing import Callable

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.key_binding.bindings.auto_suggest import load_auto_suggest_bindings
from prompt_toolkit.layout import Dimension, HSplit, Layout, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.processors import AppendAutoSuggestion, BeforeInput, Processor, Transformation, TransformationInput
from prompt_toolkit.styles import DynamicStyle, Style

from ..theme import Theme
from .frame import round_frame
from .state import ShellSession
from .toolbar import pt_style, status_row

PLACEHOLDER = "type / for commands"
STATUS_HEIGHT = 1  # rows the area under the box keeps (the slash menu will use more)


class _Placeholder(Processor):
    """A dim hint shown while the line is empty."""

    def __init__(self, get_text: Callable[[], str], get_style: Callable[[], str]) -> None:
        self.get_text, self.get_style = get_text, get_style

    def apply_transformation(self, ti: TransformationInput) -> Transformation:
        if ti.lineno == 0 and not ti.document.text:
            return Transformation([*ti.fragments, (self.get_style(), self.get_text())])
        return Transformation(ti.fragments)


class InputBox:
    def __init__(self, shell: ShellSession, history: History, completer: Completer, clock: Callable[[], float] = time.monotonic) -> None:
        self.shell, self.history, self.completer, self.clock = shell, history, completer, clock
        self.ttimeoutlen: float = 0.5  # how long a lone Esc waits to be sure it is not the start of an escape sequence
        self.timeoutlen: float = 1.0
        self.app: Application | None = None  # the application of the line being read (tests look at its screen)

    @property
    def theme(self) -> Theme:
        return self.shell.session.theme

    # ---- what a line is made of ----
    def _style(self) -> Style:
        return Style.from_dict({"auto-suggestion": pt_style(self.theme, "dim") or "italic"})

    def _prompt(self, mark: str | None) -> list[tuple[str, str]]:
        t = self.theme
        return [(pt_style(t, "dim"), (mark if mark is not None else t.prompt_mark()) + " ")]

    def _status(self) -> list[tuple[str, str]]:
        width = get_app().output.get_size().columns
        return status_row(self.shell.glance(), self.shell.activity, self.theme, width, self.clock())

    # ---- the one entry point ----
    def read(self, mark: str | None = None, *, title: str = "", plain: bool = False) -> str:
        """One line from the box. `mark` replaces the `›` (the continuation line uses `…`). `plain` is for a question: no
        completion, no suggestions, nothing stored in the command history; `title` is then shown in the top edge."""
        apps: list[Application] = []

        def accept(buff: Buffer) -> bool:
            apps[0].exit(result=buff.text)
            return True  # keep the text: validate_and_handle stores the line in the history

        buffer = Buffer(
            history=InMemoryHistory() if plain else self.history,
            completer=None if plain else self.completer,
            complete_while_typing=not plain,
            auto_suggest=None if plain else AutoSuggestFromHistory(),
            multiline=False,
            accept_handler=accept,
        )
        control = BufferControl(
            buffer,
            input_processors=[
                BeforeInput(lambda: self._prompt(mark)),
                AppendAutoSuggestion(),
                _Placeholder(lambda: "" if plain else PLACEHOLDER, lambda: pt_style(self.theme, "dim")),
            ],
        )
        window = Window(control, wrap_lines=True, dont_extend_height=True)
        status = Window(FormattedTextControl(self._status), height=Dimension(min=STATUS_HEIGHT), dont_extend_height=True)
        root = HSplit([round_frame(window, lambda: self.theme, lambda: title), status])

        kb = KeyBindings()

        @kb.add("enter")
        def _(event) -> None:
            buffer.validate_and_handle()

        @kb.add("c-c")
        def _(event) -> None:
            event.app.exit(exception=KeyboardInterrupt, style="class:aborting")

        @kb.add("c-d", filter=Condition(lambda: not buffer.text))
        def _(event) -> None:
            event.app.exit(exception=EOFError, style="class:exiting")

        app: Application = Application(
            layout=Layout(root, focused_element=window),
            key_bindings=merge_key_bindings([load_auto_suggest_bindings(), kb]),  # Right accepts the grey suggestion
            style=DynamicStyle(self._style),
            full_screen=False,
            erase_when_done=True,
        )
        app.ttimeoutlen, app.timeoutlen = self.ttimeoutlen, self.timeoutlen
        apps.append(app)
        self.app = app
        return app.run()
