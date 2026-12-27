"""The bordered input box at the bottom of the shell: one inline prompt_toolkit Application per line read.

Not a `PromptSession`: the layout is a rounded frame around the buffer with the status row under it. The application is
inline (`full_screen=False`) and erases itself on exit, so scrollback only ever holds what the loop prints: the echoed line
and the command's output. `read` behaves like `PromptSession.prompt`: it returns the line, or raises KeyboardInterrupt (Ctrl-C)
or EOFError (Ctrl-D on an empty line).

Everything that depends on the theme is read on every render, so /theme and /ascii apply at once."""

from __future__ import annotations

import asyncio
import textwrap
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from prompt_toolkit.application import Application
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.application.current import get_app
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.filters import Condition, is_searching
from prompt_toolkit.history import History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings, KeyBindingsBase, merge_key_bindings
from prompt_toolkit.key_binding.bindings.auto_suggest import load_auto_suggest_bindings
from prompt_toolkit.layout import ConditionalContainer, Dimension, HSplit, Layout, Window
from prompt_toolkit.layout.containers import AnyContainer
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.widgets import SearchToolbar
from prompt_toolkit.layout.processors import AppendAutoSuggestion, BeforeInput, Processor, Transformation, TransformationInput
from prompt_toolkit.styles import DynamicStyle, Style
from prompt_toolkit.utils import get_cwidth

from ..theme import Theme
from . import editor
from .console import above_box
from .frame import round_frame
from .menu import MENU_ROWS, as_fragments, menu_rows, order_names
from .registry import REGISTRY
from .state import BoxState, StateSource
from .toolbar import pt_style, status_row
from .types import LeaveNow

PLACEHOLDER = "type / for commands"
Mark = str | None | Callable[[], str | None]  # what stands before the text; None is the theme's `›`


class _Placeholder(Processor):
    """A dim hint shown while the line is empty."""

    def __init__(self, get_text: Callable[[], str], get_style: Callable[[], str]) -> None:
        self.get_text, self.get_style = get_text, get_style

    def apply_transformation(self, ti: TransformationInput) -> Transformation:
        if ti.lineno == 0 and not ti.document.text:
            return Transformation([*ti.fragments, (self.get_style(), self.get_text())])
        return Transformation(ti.fragments)


class ResizeWatch:
    """Notices a changed terminal width and says, once the width has held still for `debounce` seconds, that the screen needs a
    repaint. The terminal re-wraps what is on the screen when the width changes, and the box only erases the rows it drew."""

    def __init__(self, debounce: float = 0.15) -> None:
        self.debounce = debounce
        self.width: int | None = None
        self.changed_at = 0.0
        self.dirty = False

    def touch(self, now: float) -> None:
        """The terminal said it was resized (prompt_toolkit's own resize handling, which also catches a drag that ends at the
        width it began at: the width alone would show no change)."""
        self.changed_at, self.dirty = now, True

    def poll(self, width: int, now: float, ready: bool = True) -> bool:
        """True once per resize (`ready` False holds it back: a question is open)."""
        if self.width is None:
            self.width = width
        elif width != self.width:
            self.width, self.changed_at, self.dirty = width, now, True
        if self.dirty and ready and now - self.changed_at >= self.debounce:
            self.dirty = False
            return True
        return False

    def reset(self) -> bool:
        """Clear any pending debounced resize and return True if one was pending."""
        was_dirty = self.dirty
        self.changed_at = 0.0
        self.dirty = False
        return was_dirty


class Finish(Protocol):
    """What the keys call when the line is done: with the text, or with the exception `read` raises."""

    def __call__(self, result: str = "", error: type[BaseException] | None = None) -> None: ...


@dataclass(frozen=True)
class BoxParts:
    """What an application needs to show one box."""

    buffer: Buffer
    root: HSplit
    focus: Window
    keys: KeyBindingsBase


class InputBox:
    keeps_text = True  # after Enter the text stays in the buffer (the box goes away); a box that stays is emptied

    def __init__(self, source: StateSource, history: History, completer: Completer, clock: Callable[[], float] = time.monotonic) -> None:
        self.source, self.history, self.completer, self.clock = source, history, completer, clock
        self.ttimeoutlen: float = 0.5  # how long a lone Esc waits to be sure it is not the start of an escape sequence
        self.timeoutlen: float = 1.0
        self.job_active: Callable[[], bool] = lambda: self.state.job_active  # a job works: Esc stops it, Ctrl-C counts
        self.on_stop: Callable[[], object] = lambda: None  # Esc on an empty line
        self.on_interrupt: Callable[[], int] = lambda: 0  # Ctrl-C on an empty line; returns how many presses there have been
        self.pull_back: Callable[[], str | None] = lambda: None  # Up on an empty line: the newest queued line
        self.queue_waits: Callable[[], bool] = lambda: self.state.queue_waits  # lines are queued
        self.drain_ready: Callable[[], bool] = lambda: False  # the job ended and queued lines can run now
        self.pump: Callable[[], object] | None = None  # the run controller's `pump` (set by the loop)
        self.console = None  # the ShellConsole the pump's output goes to
        self.app: Application | None = None  # the application of the line being read (tests look at its screen)
        self._cs = None  # the CompleteState the menu was last synced to
        self._items: list[Completion] = []  # what the menu lists, in menu order
        self._selected: int | None = None  # the highlighted row; the typed text is never changed by moving it
        self.run_editor: editor.RunEditor = editor.default_run_editor  # Ctrl+G; a test replaces it
        self.notices: list[str] = []  # what the box could not say itself; the loop points `notify` at the console
        self.notify: Callable[[str], None] = self.notices.append
        self.show_sheet: Callable[[], None] = lambda: None  # `?` on an empty line; the loop points it at the console
        self.resize = ResizeWatch()
        self._styled_for: Theme | None = None  # the theme `_built_style` was made from
        self._built_style: Style | None = None

    @property
    def state(self) -> BoxState:
        """What the shell looks like now. The box asks for this and nothing else, so it may run on another thread than the shell."""
        return self.source.box_state()

    @property
    def theme(self) -> Theme:
        return self.state.theme

    @property
    def reduced_motion(self) -> bool:
        return self.state.reduced_motion

    def refresh_seconds(self, active: bool) -> float | None:
        """How often the box redraws by itself: never when idle, about six times a second while a run works (the spinner), and
        once a second with `ui.reduced_motion` (the elapsed time still moves, nothing else does)."""
        if not active:
            return None
        return 1.0 if self.reduced_motion else 0.15

    # ---- what a line is made of ----
    def _style(self) -> Style:
        """One `Style` per theme: prompt_toolkit repaints the whole box whenever it is handed a new one. The session makes a
        new `Theme` when the theme, ASCII or colour setting changes."""
        theme = self.theme
        if theme is not self._styled_for:
            self._styled_for = theme
            self._built_style = Style.from_dict({
                "auto-suggestion": pt_style(theme, "dim") or "italic",
                "search-toolbar": pt_style(theme, "dim"),
                "search-toolbar.text": pt_style(theme, "text"),
            })  # fmt: skip
        return self._built_style

    def _prompt(self, mark: Mark) -> list[tuple[str, str]]:
        t = self.theme
        mark = mark() if callable(mark) else mark
        return [(pt_style(t, "dim"), (mark if mark is not None else t.prompt_mark()) + " ")]

    def _status(self) -> list[tuple[str, str]]:
        width = get_app().output.get_size().columns
        s = self.state
        return status_row(s.numbers, s.activity, s.theme, width, self.clock(), s.reduced_motion)

    # ---- the slash menu: state ----
    @staticmethod
    def _is_name_menu(buffer: Buffer) -> bool:
        text = buffer.text
        return text.startswith("/") and not any(ch.isspace() for ch in text)

    def _sync(self, buffer: Buffer) -> list[Completion]:
        """The rows the menu lists now (empty: it is closed). A new set of completions resets the highlight: the first row for
        command names, nothing for arguments, so Enter on an argument runs the line as typed unless you moved."""
        cs = buffer.complete_state
        if cs is None or not cs.completions:
            self._cs, self._items, self._selected = None, [], None
            return self._items
        if cs is not self._cs or len(cs.completions) != len(self._items):
            self._cs = cs
            if self._is_name_menu(buffer):
                self._items, self._selected = order_names(cs.completions, buffer.text), 0
            else:
                self._items, self._selected = list(cs.completions), None
        return self._items

    def _menu(self, buffer: Buffer) -> list[tuple[str, str]]:
        items = self._sync(buffer)
        width = get_app().output.get_size().columns
        return as_fragments(menu_rows(items, self._selected, width, self.theme, self._menu_rows()))

    def _menu_rows(self) -> int:
        return MENU_ROWS

    def _move(self, buffer: Buffer, step: int) -> None:
        items = self._sync(buffer)
        if not items:
            return
        if self._selected is None:
            self._selected = 0 if step > 0 else len(items) - 1
        else:
            self._selected = (self._selected + step) % len(items)

    def _accept(self, buffer: Buffer, completion: Completion) -> bool:
        """Put `completion` in the line. For a command name, True means it can run as it is (it needs no argument);
        otherwise a space follows it and the line waits for the rest."""
        name_menu = self._is_name_menu(buffer)
        buffer.apply_completion(completion)
        if not name_menu:
            return False
        spec = REGISTRY.get(completion.text.lstrip("/").lower())
        if spec is not None and not spec.needs_argument:
            return True
        buffer.insert_text(" ")
        return False

    def _enter(self, buffer: Buffer) -> None:
        items = self._sync(buffer)
        if items and self._selected is not None:
            c = items[self._selected]
            before = buffer.document.text_before_cursor
            typed = before[len(before) + c.start_position :]
            if c.text != typed:  # the highlighted item is exactly what is typed already: run the line as typed
                if self._accept(buffer, c):
                    buffer.validate_and_handle()  # a command without a required argument runs at once
                return  # otherwise: filled in, and waiting
        buffer.validate_and_handle()

    def _tab(self, buffer: Buffer) -> None:
        items = self._sync(buffer)
        if items:
            if self._accept(buffer, items[self._selected if self._selected is not None else 0]):
                buffer.insert_text(" ")  # Tab only completes: a command that could run is left waiting too
        else:
            buffer.start_completion(select_first=False)

    def _open_sheet(self, app: Application) -> None:
        asyncio.ensure_future(above_box(app, self.show_sheet))

    def _edit_externally(self, buffer: Buffer) -> None:
        """Ctrl+G: hand the text to the editor with the terminal given back to it, then put the result in the box."""

        def work() -> None:
            res = editor.edit_text(buffer.text, self.state.env, self.run_editor)
            if res.text is not None:
                buffer.text = res.text
                buffer.cursor_position = len(res.text)
            if res.warning:
                self.notify(res.warning)

        run_in_terminal(work)

    # ---- what a box is made of ----
    def build(self, mark: Mark, title: str, plain: bool, finish: Finish) -> BoxParts:
        """The buffer, layout and keys of one box, without an application. The keys only say that the line is done (`finish`);
        what happens then is up to the application that shows the box."""
        buffer = self._buffer(plain, finish)
        menu_open = Condition(lambda: not is_searching() and bool(self._sync(buffer)))
        root, focus = self._layout(buffer, menu_open, mark, title, plain)
        return BoxParts(buffer, root, focus, self._keys(buffer, menu_open, plain, finish))

    def _buffer(self, plain: bool, finish: Finish) -> Buffer:
        def accept(buff: Buffer) -> bool:
            finish(buff.text)
            return self.keeps_text  # either way validate_and_handle stores the line in the history first

        return Buffer(
            history=InMemoryHistory() if plain else self.history,
            completer=None if plain else self.completer,
            complete_while_typing=not plain,
            auto_suggest=None if plain else AutoSuggestFromHistory(),
            multiline=not plain,  # Enter submits (`_keys`); Ctrl+J adds a line
            accept_handler=accept,
        )

    def _layout(self, buffer: Buffer, menu_open: Condition, mark: Mark, title: str, plain: bool) -> tuple[HSplit, Window]:
        """The whole box, and the window in it that has the focus."""
        search = SearchToolbar(ignore_case=True)  # Ctrl+R: replaces the status row while it is open
        control = BufferControl(
            buffer,
            search_buffer_control=None if plain else search.control,
            preview_search=not plain,  # off by default in prompt_toolkit: without it the box keeps showing the old text while you search
            input_processors=[
                BeforeInput(lambda: self._prompt(mark)),
                AppendAutoSuggestion(),
                _Placeholder(lambda: "" if plain else PLACEHOLDER, lambda: pt_style(self.theme, "dim")),
            ],
        )

        def line_prefix(lineno: int, wrap_count: int):
            if lineno == 0:
                return []
            return [(pt_style(self.theme, "dim"), self.theme.cont_mark() + " " if wrap_count == 0 else "  ")]

        window = Window(control, wrap_lines=True, dont_extend_height=True, get_line_prefix=line_prefix, height=self._text_height)
        reserve = 1 if plain else MENU_ROWS  # rows kept under the box so the menu can open without the terminal scrolling
        status = Window(FormattedTextControl(self._status), height=Dimension(min=reserve), dont_extend_height=True)
        menu = Window(FormattedTextControl(lambda: self._menu(buffer)), height=Dimension(min=reserve), dont_extend_height=True)

        def columns() -> int:
            return get_app().output.get_size().columns

        def title_fits() -> bool:
            return get_cwidth(title) + 4 <= columns()  # a space on each side of it and the two corners

        def wrapped_title() -> list[tuple[str, str]]:
            return [(pt_style(self.theme, "text"), "\n".join(textwrap.wrap(title, max(1, columns() - 1))))]

        question = Window(FormattedTextControl(wrapped_title), dont_extend_height=True)
        root = self._arrange(
            question=ConditionalContainer(question, filter=Condition(lambda: not title_fits())),
            frame=round_frame(window, lambda: self.theme, lambda: title if title_fits() else ""),
            menu=menu, menu_open=menu_open, status=status, search=search,
        )  # fmt: skip
        return root, window

    def _text_height(self) -> Dimension | None:
        """How high the text may grow (None: as high as it needs)."""
        return None

    def _arrange(self, *, question: AnyContainer, frame: AnyContainer, menu: Window, menu_open: Condition, status: Window, search: AnyContainer) -> HSplit:
        """The parts from top to bottom. The menu takes the place of the status row, under the box."""
        return HSplit([
            question,
            frame,
            ConditionalContainer(menu, filter=menu_open),
            ConditionalContainer(status, filter=~menu_open & ~is_searching),
            search,
        ])  # fmt: skip

    def _keys(self, buffer: Buffer, menu_open: Condition, plain: bool, finish: Finish) -> KeyBindingsBase:
        kb = KeyBindings()

        @kb.add("enter", filter=~is_searching)  # in a search Enter accepts it: the match stays in the box, a second Enter submits
        def _(event) -> None:
            self._enter(buffer)

        @kb.add("c-j", filter=Condition(lambda: not plain))
        def _(event) -> None:
            buffer.insert_text("\n")  # prompt_toolkit's own Ctrl+J would press Enter

        @kb.add("c-g", filter=Condition(lambda: not plain) & ~is_searching)  # in a search Ctrl+G cancels it
        def _(event) -> None:
            self._edit_externally(buffer)

        @kb.add("?", filter=Condition(lambda: not plain and not buffer.text) & ~menu_open & ~is_searching)
        def _(event) -> None:
            self._open_sheet(event.app)  # the line stays empty

        @kb.add("up", filter=Condition(lambda: not plain and not buffer.text and self.queue_waits()) & ~menu_open & ~is_searching)
        def _(event) -> None:
            text = self.pull_back()  # a queued line comes back into the box instead of running
            if text is not None:
                buffer.text = text
                buffer.cursor_position = len(text)

        @kb.add("tab", filter=Condition(lambda: not plain))
        def _(event) -> None:
            self._tab(buffer)

        @kb.add("down", filter=menu_open)
        def _(event) -> None:
            self._move(buffer, 1)

        @kb.add("up", filter=menu_open)
        def _(event) -> None:
            self._move(buffer, -1)

        @kb.add("escape", filter=menu_open, eager=True)
        def _(event) -> None:
            buffer.complete_state = None  # the next typed character opens the menu again

        @kb.add("escape", filter=Condition(lambda: not plain and self.job_active() and not buffer.text) & ~menu_open & ~is_searching, eager=True)
        def _(event) -> None:
            self.on_stop()  # Esc on an empty line stops the run; in a search, with text, or with a menu open it does what it did

        @kb.add("c-c")
        def _(event) -> None:
            if plain or buffer.text or not self.job_active():
                finish(error=KeyboardInterrupt)  # idle, or text to clear: as always
                return
            if self.on_interrupt() >= 3:
                finish(error=LeaveNow)
            else:
                event.app.invalidate()

        @kb.add("c-d", filter=Condition(lambda: not buffer.text))
        def _(event) -> None:
            finish(error=EOFError)

        return merge_key_bindings([load_auto_suggest_bindings(), kb])  # Right accepts the grey suggestion

    # ---- the one entry point ----
    def read(self, mark: str | None = None, *, title: str = "", plain: bool = False) -> str:
        """One line from the box. `mark` replaces the `›` (the continuation line uses `…`). `plain` is for a question: no
        completion, no suggestions, nothing stored in the command history; `title` is then shown in the top edge, or wrapped above the
        box when the window is too narrow for it."""

        def finish(result: str = "", error: type[BaseException] | None = None) -> None:
            if error is None:
                app.exit(result=result)
            else:
                app.exit(exception=error, style="class:exiting" if error is EOFError else "class:aborting")

        parts = self.build(mark, title, plain, finish)
        app: Application = Application(
            layout=Layout(parts.root, focused_element=parts.focus),
            key_bindings=parts.keys,
            style=DynamicStyle(self._style),
            full_screen=False,
            erase_when_done=True,
        )
        app.ttimeoutlen, app.timeoutlen = (0.05 if self.job_active() else self.ttimeoutlen), self.timeoutlen  # a lone Esc must stop a run quickly
        redraw_after_resize = app._on_resize

        def on_resize() -> None:
            self.resize.touch(self.clock())
            redraw_after_resize()

        app._on_resize = on_resize  # type: ignore[method-assign] # the signal handler (Unix) and the size poll (Windows) both call it
        self.app = app
        try:
            def start_tasks() -> None:
                app.create_background_task(self._tick(app, parts.buffer, plain))
                app.create_background_task(self._animate(app))

            result = app.run(pre_run=start_tasks)
        except BaseException:
            if not plain:
                self.resize.reset()
            raise
        if not plain and self.resize.reset() and self.console is not None:
            self.console.repaint(self.console.screen.room())
        return result

    def after_job(self) -> None:
        """A job ended while no box was open: repaint now if a resize is waiting out its debounce."""
        if self.resize.reset():
            self.console.repaint(self.console.screen.room())

    def close(self) -> None:
        """Leaving the shell: a resize that still waits is dropped, without clearing the screen."""
        self.resize.reset()

    TICK_S = 0.1  # how often a running job is pumped while the box is open

    async def _animate(self, app: Application) -> None:
        """Redraw the status row while a job works, and once more when it ends. Not prompt_toolkit's `refresh_interval`: it is read
        only when the application starts, so a box open when a job ended went on redrawing until the next input."""
        while True:
            interval = self.refresh_seconds(self.state.working)
            await asyncio.sleep(interval or self.TICK_S)
            if interval is not None:
                app.invalidate()

    async def _tick(self, app: Application, buffer: Buffer, plain: bool = False) -> None:
        """While the box is open, show what a running job produced: pump it (every write is deferred), then print it above the
        box in one go (see `above_box`)."""
        while True:
            await asyncio.sleep(self.TICK_S)
            if self.console is None:
                continue
            repaint = self.resize.poll(app.output.get_size().columns, self.clock(), ready=not plain)  # never during a question: it waits for the next box
            job_ended = False
            if self.pump is not None:
                self.console.defer = True
                try:
                    job_ended = self.pump() is True  # the loop's `tick`; a bare controller.pump() returns a line count
                finally:
                    self.console.defer = False
                app.ttimeoutlen = 0.05 if self.job_active() else self.ttimeoutlen
            if job_ended and self.resize.reset():
                repaint = True  # a resize was waiting out its debounce
            if repaint:
                # the screen is cleared and the newest blocks printed fresh, the box drawn under them
                await above_box(app, lambda: self.console.repaint(self.console.screen.room()))
                app.invalidate()
            elif self.console.pending:
                await above_box(app, self.console.flush)
                app.invalidate()  # idle ticks draw nothing at all: the status row is redrawn by `_animate` while a job works
            if not plain and not buffer.text and self.drain_ready():  # a question waits for its answer
                app.exit(result="")  # the job ended with lines queued: hand control back to the loop, which runs them
