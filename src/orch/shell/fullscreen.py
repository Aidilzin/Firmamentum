"""The full-screen shell: a screen of its own with the transcript above and the input box pinned at the bottom.

This is the screen thread (the main one). It owns the terminal: the application, the keys, the typed text, the scroll position and
every byte that is written. The shell itself runs in `threads.LoopThread`; what is shown comes from the block log and from
`RemoteBox.view`, and nothing here touches the Session or the ShellSession once the loop runs."""

from __future__ import annotations

import asyncio
import os
import signal
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator

from prompt_toolkit.application import Application, create_app_session, get_app
from prompt_toolkit.filters import is_searching
from prompt_toolkit.history import History
from prompt_toolkit.input import Input
from prompt_toolkit.key_binding import DynamicKeyBindings, KeyBindings, merge_key_bindings
from prompt_toolkit.layout import ConditionalContainer, Dimension, DynamicContainer, HSplit, Layout, Window
from prompt_toolkit.output import Output
from prompt_toolkit.output.defaults import create_output
from prompt_toolkit.search import stop_search
from prompt_toolkit.styles import DynamicStyle

from .. import gitproc, sandbox
from ..adapters import process
from .complete import OrchCompleter
from .console import SYNC_BEGIN, SYNC_END, ShellConsole, own_stdout
from .draw import Words
from .inputbox import BoxParts, InputBox
from .menu import MENU_ROWS
from .pane import Pane, PaneControl
from .repl import ShellLoop
from .state import ShellSession
from .terminal import Terminal
from .threads import Answer, Key, Line, LoopThread, Prompt, RemoteBox, Requeue, Say, Stray
from .toolbar import Fragments, loop_row, pt_style
from .types import LeaveNow

CLEANUP_S = 5.0  # what cleaning up may take after the third Ctrl-C
STOPPING = "Stopping, cleaning up (up to 5 s). Ctrl-C again to quit now."
SHOW_BUSY_S = 0.5  # a command that takes longer than this is named in the status row
WATCH_S = 0.1  # how often the window size and the loop are looked at
HINT_S = 4.0
DRAG_HINT = "Shift+drag selects, Enter copies"
BOX_ROWS = 6  # the frame, one line of text, the status row and two rows of the transcript: what the menu must leave free


class NoFullScreen(Exception):
    """It failed before its first frame; the terminal is as it was."""


class ScreenBox(InputBox):
    """The input box as a part of the screen: it stays when a line is submitted, and its menu opens above it."""

    keeps_text = False

    def __init__(self, screen: FullScreen, history: History) -> None:
        super().__init__(screen.remote, history, OrchCompleter(screen.remote))
        self._screen = screen

    def _arrange(self, *, question, frame, menu: Window, menu_open, status: Window, search) -> HSplit:
        menu.height = Dimension(min=1)
        status.height = Dimension.exact(1)
        return HSplit([ConditionalContainer(menu, filter=menu_open), question, frame, ConditionalContainer(status, filter=~is_searching), search])

    def _menu_rows(self) -> int:
        return max(2, min(MENU_ROWS, get_app().output.get_size().rows - BOX_ROWS))

    def _text_height(self) -> Dimension:
        return Dimension(min=1, max=max(1, get_app().output.get_size().rows // 2 - 2))

    def _status(self) -> Fragments:
        return self._screen.status() or super()._status()

    def _open_sheet(self, app: Application) -> None:
        self.show_sheet()


class FullScreen:
    """One application for the whole life of the shell. `run` returns when the loop has ended."""

    def __init__(self, shell: ShellSession, history: History, output: Output, input: Input | None = None,
                 mouse: bool = True, clock: Callable[[], float] = time.monotonic, exit_now: Callable[[int], object] = os._exit) -> None:  # fmt: skip
        self.clock, self.output, self._exit_now = clock, output, exit_now
        self.remote = RemoteBox(shell, clock, wake=lambda: self._on_screen(self._changed))
        self.console = ShellConsole(
            lambda: shell.session.theme, write=lambda text: self._on_screen(self._changed), transcript=lambda: shell.transcript,
            clear=lambda: self._on_screen(self._changed), title=lambda text: self._on_screen(self._set_title, text), bell=lambda: self._on_screen(self._ring),
        )  # fmt: skip
        self.loop = ShellLoop(shell, self.console, self.remote)
        self.loop.on_line, self.loop.counts_presses = self.remote.started, False
        self.farewell = ""
        self.loop.say_farewell = self._keep_farewell
        self.remote.give_back = lambda text: self._on_screen(self._given_back, text)
        self.pane = Pane(self.console.log)
        self.terminal = Terminal(output, mouse=mouse)
        self.thread: LoopThread | None = None
        self.drawn = False  # the first frame is on the screen
        self._posted = 0  # lines sent to the loop
        self._presses = 0
        self._job = 0  # the job the presses are for
        self._answered = 0  # the last question that has its answer: its box is gone at once
        self._question: tuple[int, BoxParts] | None = None
        self._size: object = None
        self._hint_until = 0.0
        self._leaving = False

        self.box = box = ScreenBox(self, history)
        box.job_active = self._counts
        box.on_interrupt = self._press
        box.on_stop = self._stop
        box.pull_back = lambda: self.remote.post(Key("pull_back"))
        box.show_sheet = lambda: (self.pane.newest(), self.remote.post(Key("sheet")))
        box.notify = lambda text: self.remote.post(Say(text))
        self._line = box.build(lambda: self._prompt.mark if self._prompt else None, "", False, self._submit)
        transcript = Window(PaneControl(self.pane, lambda: box.theme, self._dragged), height=Dimension(min=1, weight=1), always_hide_cursor=True)
        self.app: Application = Application(
            layout=Layout(HSplit([transcript, DynamicContainer(lambda: self._parts.root)]), focused_element=self._line.focus),
            key_bindings=merge_key_bindings([DynamicKeyBindings(lambda: self._parts.keys), self._scroll_keys()]),
            style=DynamicStyle(box._style), full_screen=True, mouse_support=True, enable_page_navigation_bindings=False, input=input, output=output,
        )  # fmt: skip
        self.app.timeoutlen = box.timeoutlen
        self.app._on_resize = self._draw_all  # type: ignore[method-assign] # its own goes back by rows that are gone when the window got smaller
        self.app.before_render += lambda _: output.write_raw(SYNC_BEGIN)  # a frame appears all at once
        self.app.after_render += lambda _: self._after_render()

    # ---- the box: the line, or the question that is open ----
    @property
    def _prompt(self) -> Prompt | None:
        return self.remote.view.prompt

    @property
    def _parts(self) -> BoxParts:
        return self._question[1] if self._question else self._line

    def _changed(self) -> None:
        """The loop has something new: open or close a question, and draw."""
        prompt = self._prompt
        want = prompt if prompt is not None and prompt.plain and prompt.id != self._answered else None
        if want is None and self._question is not None:
            self._question = None  # what was half typed before the question is still in the line
            self.app.layout.focus(self._line.focus)
        elif want is not None and (self._question is None or self._question[0] != want.id):
            self._question = (want.id, self.box.build(want.mark, want.title, True, self._answer))
            self.app.layout.focus(self._question[1].focus)
        if not self._counts():
            self._presses = 0
        self.app.ttimeoutlen = 0.05 if self._counts() else self.box.ttimeoutlen  # a lone Esc must stop a run quickly
        self.app.invalidate()

    def _submit(self, result: str = "", error: type[BaseException] | None = None) -> None:
        """The line is done."""
        prompt = self._prompt
        if error is LeaveNow:
            self.leave_now()
        elif error is EOFError:
            self.remote.post(Key("end"))
        elif error is not None:  # Ctrl-C with text, or with nothing to stop
            if is_searching():
                stop_search()
            self._line.buffer.reset()
            if prompt is not None and prompt.mark is not None:
                self.remote.post(Answer(prompt.id, None))  # a line that goes on is dropped whole
        elif result.strip() or (prompt is not None and prompt.mark is not None):
            self._posted += 1
            self.remote.post(Line(result))
            self.pane.newest()

    def _answer(self, result: str = "", error: type[BaseException] | None = None) -> None:
        """The question is done. Nothing typed is No, and leaves the view where it is."""
        if self._question is None:
            return
        if error is not None and self._stuck() is not None:
            if self._press() >= 3:
                self.leave_now()
            return
        self._answered = self._question[0]
        self.remote.post(Answer(self._answered, None if error else result))
        if result.strip():
            self.pane.newest()
        self._changed()

    def _given_back(self, text: str) -> None:
        buffer = self._line.buffer
        if buffer.text:
            self.remote.post(Requeue(text))  # you typed on meanwhile
            return
        buffer.text = text
        buffer.cursor_position = len(text)

    # ---- stopping ----
    def _stuck(self) -> float | None:
        return self.thread.stuck_for(self.clock()) if self.thread else None

    def _counts(self) -> bool:
        """There is something for Ctrl-C to stop."""
        view = self.remote.view
        return view.box.job_active or view.busy is not None or self._stuck() is not None

    def _press(self) -> int:
        """A Ctrl-C with an empty box. This thread counts, because a loop that is stuck cannot."""
        view = self.remote.view
        if view.job != self._job:
            self._job, self._presses = view.job, 0
        shown = view.box.activity.presses if view.box.job_active and view.box.activity else 0
        self._presses = max(self._presses, shown) + 1
        if self._presses < 3:
            if view.box.job_active:
                self.remote.post(Key("press"))
                if view.busy is not None:
                    gitproc.hurry()
            elif view.busy is not None and self.thread is not None:
                self.thread.end_command()
        return self._presses

    def _stop(self) -> None:
        """Esc with an empty box: as a first Ctrl-C, for a job only."""
        if self.remote.view.box.job_active:
            self._presses = max(1, self._presses)
            self.remote.post(Key("stop"))

    def leave_now(self) -> None:
        """The third Ctrl-C, or Ctrl+Break: does not ask the loop, which may be stuck. The children are told to end, the terminal comes
        back at once, and only then is there time to clean up. Does not return (a fourth press ends the process as it is)."""
        if self._leaving:
            self._exit_now(130)
            return
        self._leaving = True
        for sig in (signal.SIGINT, getattr(signal, "SIGBREAK", signal.SIGINT)):
            signal.signal(sig, lambda *_: self._exit_now(130))
        controller = self.loop.controller
        controller.abandon()
        process.terminate_jobs()
        gitproc.hurry()
        self.terminal.restore()
        self._say(STOPPING)
        end = time.monotonic() + CLEANUP_S
        said: list[str] = []

        def clean() -> None:
            process.kill_all_live()
            controller.wait(CLEANUP_S)  # the worker writes its step back
            sandbox.sweep_mine(said.append)  # killing the docker CLI leaves its container running

        cleaning = threading.Thread(target=clean, name="orch-cleanup", daemon=True)
        cleaning.start()
        while cleaning.is_alive() and time.monotonic() < end:
            time.sleep(0.05)  # in short steps: on Windows a signal waits for the main thread to run
        for text in [*gitproc.LEFT_LOCKS, *said]:
            self._say(text)
        self._exit_now(130)

    def _say(self, text: str) -> None:
        """A plain line on the old screen."""
        try:
            self.output.write(text + "\r\n")
            self.output.flush()
        except OSError:
            pass

    # ---- keys and the mouse ----
    def _scroll_keys(self) -> KeyBindings:
        kb = KeyBindings()
        for key, move in {
            "pageup": lambda: self.pane.page(-1), "pagedown": lambda: self.pane.page(1), "c-up": lambda: self.pane.scroll(-1),
            "c-down": lambda: self.pane.scroll(1), "c-home": self.pane.oldest, "c-end": self.pane.newest, "c-l": self._draw_all,
        }.items():  # fmt: skip
            kb.add(key, eager=True)(lambda event, move=move: move())
        return kb

    def _dragged(self) -> None:
        self._hint_until = self.clock() + HINT_S

    # ---- the status row ----
    def status(self) -> Fragments | None:
        """The row when it is not the usual one: orch does not answer, works on a command, or a hint about the mouse."""
        now, view, theme = self.clock(), self.remote.view, self.box.theme
        width = self.output.get_size().columns
        waiting = self._posted - view.taken
        lines = f"{waiting} line{'' if waiting == 1 else 's'} waiting" if waiting > 0 else ""
        stuck = self._stuck()
        if stuck is not None:
            left = max(1, 3 - self._presses)
            tail = f"Ctrl-C {left} time{'' if left == 1 else 's'} to quit" + (f" {theme.sym('star_pending')} {lines}" if lines else "")
            return loop_row(theme, width, "orch is not answering", stuck, tail, warn=True)
        if view.busy is not None and now - view.busy.since >= SHOW_BUSY_S:
            return loop_row(theme, width, view.busy.text, now - view.busy.since, lines)
        if now < self._hint_until:
            return [(pt_style(theme, "dim"), f"  {DRAG_HINT}"[:width])]
        return None

    # ---- what other threads may call ----
    def _on_screen(self, what: Callable, *args) -> None:
        """Run it on this thread, soon. Before the application runs and after it ended there is nothing to draw."""
        loop = self.app.loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(what, *args)
            except RuntimeError:  # it closed in this moment
                pass

    def _set_title(self, text: str) -> None:
        self.output.set_title(text)
        self.output.flush()

    def _ring(self) -> None:
        self.output.bell()
        self.output.flush()

    def _keep_farewell(self, text: str) -> None:
        self.farewell = self.console.render(Words(text, "dim"))

    # ---- the application ----
    def _after_render(self) -> None:
        self.output.write_raw(SYNC_END)
        self.output.flush()
        self._size = self.output.get_size()
        if not self.drawn:
            self.drawn = True
            assert self.thread is not None
            self.thread.start()  # only now: until the first frame, inline mode can still take over

    def _draw_all(self) -> None:
        """Every cell again, from the top left corner: after a resize, and for Ctrl+L."""
        self.output.write_raw(SYNC_BEGIN)
        self.app.renderer.reset(leave_alternate_screen=False)
        self.output.reset_attributes()
        self.output.erase_screen()
        self.output.cursor_goto(0, 0)
        self._size = self.output.get_size()
        self.app.invalidate()

    async def _watch(self) -> None:
        """Ten times a second: did the window change, did the loop end, does the status row move?"""
        last, was_odd = self.clock(), False
        while True:
            await asyncio.sleep(WATCH_S)
            if self.thread is not None and self.thread.ended.is_set():
                self.app.exit()
                return
            if self.output.get_size() != self._size:  # prompt_toolkit looks only twice a second, and misses a resize while it starts
                self._draw_all()
            now, view = self.clock(), self.remote.view
            odd = view.busy is not None or self._stuck() is not None or now < self._hint_until
            every = 1.0 if odd else self.box.refresh_seconds(view.box.working)
            if odd != was_odd or (every is not None and now - last >= every):
                last, was_odd = now, odd
                self._changed()

    def run(self, begin: Callable[[ShellConsole], None]) -> int:
        """`begin` shows what the shell opens with; it runs on the loop thread."""

        def work() -> int:
            begin(self.console)
            return self.loop.run()

        self.thread = LoopThread(self.remote, work, on_end=lambda: self._on_screen(self._ended))

        def before() -> None:
            asyncio.get_running_loop().set_exception_handler(self._failed)
            self.app.create_background_task(self._watch())

        try:
            with self.terminal, _own_break(self.leave_now), own_stdout(lambda text: self.remote.post(Stray(text))):
                self.app.run(pre_run=before, set_exception_handler=False)
        except BaseException as e:
            if not self.drawn and isinstance(e, Exception):
                raise NoFullScreen(str(e) or type(e).__name__) from e
            raise
        finally:
            if self.drawn and not self.thread.ended.is_set():  # the screen failed while the loop works: nothing may go on unseen
                self.loop.controller.abandon()
                process.kill_all_live()
                self.loop.controller.wait(CLEANUP_S)
        if self.thread.error is not None:
            raise self.thread.error
        if self.farewell:
            self.output.write_raw(self.farewell.replace("\n", "\r\n"))
            self.output.flush()
        return self.thread.code or 0

    def _ended(self) -> None:
        if self.app.is_running and not self.app.future.done():
            self.app.exit()

    def _failed(self, loop, context) -> None:
        """An error in a key, a frame or a task: leave with it, so that it is shown on the old screen."""
        error = context.get("exception") or RuntimeError(context.get("message", "unknown error"))
        if self.app.future is not None and not self.app.future.done():
            self.app.exit(exception=error)


@contextmanager
def _own_break(leave: Callable[[], object]) -> Iterator[None]:
    """Ctrl+Break would end orch on the spot and leave its screen on; it leaves the way the third Ctrl-C does."""
    if not hasattr(signal, "SIGBREAK") or threading.current_thread() is not threading.main_thread():
        yield
        return
    before = signal.signal(signal.SIGBREAK, lambda *_: leave())
    try:
        yield
    finally:
        signal.signal(signal.SIGBREAK, before)


def run_full(shell: ShellSession, begin: Callable[[ShellConsole], None], history: History, *, input: Input | None = None, output: Output | None = None) -> int:
    """The shell on a screen of its own. Raises NoFullScreen when it could not start; an error of the shell is raised as it is, once
    the terminal is back."""
    cfg = shell.session.config_or_none
    try:
        with create_app_session(input=input, output=output or create_output()) as session:
            screen = FullScreen(shell, history, session.output, input, mouse=cfg is None or cfg.ui.mouse)
    except Exception as e:  # noqa: BLE001 - inline mode does not need any of it
        raise NoFullScreen(str(e) or type(e).__name__) from e
    return screen.run(begin)
