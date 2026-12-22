"""ShellConsole: the one way anything reaches the screen from the shell.

Rich renderables are rendered to an ANSI string with the *current* theme (read on every call, so /theme applies at once)
and written through prompt_toolkit. Nothing else in `orch.shell` may print: a test greps for that.

Untrusted text (model output, test output, diffs, config errors) goes through `line`/`lines`, which turn control characters
into visible `^X` marks, so a terminal escape in a diff cannot move the cursor, retitle the window or hide text (audit M12).
The one-shot CLI is unchanged."""

from __future__ import annotations

import io
import shutil
from contextlib import nullcontext
from typing import Callable, ContextManager

from prompt_toolkit import print_formatted_text
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.shortcuts import clear as clear_terminal
from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from ..theme import DEMONS, Theme, demon_name, one_line, safe
from .blocks import BlockLog
from .toolbar import COMPACT_WIDTH
from .transcript import Transcript

PATH_TOOLS = ("Read", "Edit", "Write", "NotebookEdit")  # their target is a file: its name is at the end


def clip(text: str, room: int, mark: str, keep_end: bool = False) -> str:
    """`text` in at most `room` cells, cut at the end (or at the start with `keep_end`) and marked."""
    if cell_len(text) <= room:
        return text
    room -= cell_len(mark)
    if room <= 0:
        return ""
    while cell_len(text) > room:
        text = text[1:] if keep_end else text[:-1]
    return mark + text if keep_end else text + mark


class _ActivityLine:
    """One tool call of a demon (or the "+N more" of a burst), drawn at the width and theme of the moment:
    `  ◆ Maxwell ▸ Edit src/a.py`, and `  ◆ Edit a.py` when the terminal is narrow. Both strings come from the agent."""

    def __init__(self, get_theme: Callable[[], Theme], role: str, tool: str, target: str, more: int) -> None:
        self.get_theme, self.role, self.tool, self.target, self.more = get_theme, role, tool, target, more

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        theme, width = self.get_theme(), options.max_width
        narrow = width < COMPACT_WIDTH
        if self.role in DEMONS:
            glyph, name, style = theme.demon_glyph(self.role), demon_name(self.role), theme.demon_style(self.role, bold=True)
        else:  # /ask: no demon
            glyph, name, style = theme.sym("star_run"), self.role, theme.style("text", True)
        line = Text(no_wrap=True)
        line.append(f"  {glyph} ", style=style)
        if not narrow:
            line.append(name, style=style)
            line.append(f" {theme.activity_arrow()} ", style=theme.style("dim"))
        mark = "..." if theme.ascii else "…"
        if self.more:
            body = f"+{self.more} more"
        else:
            tool, target = one_line(self.tool), one_line(self.target)
            if theme.ascii:
                target = target.replace("…", "...")  # the cut mark of a very long target
            is_path = tool in PATH_TOOLS
            if narrow and is_path:
                target = target.rsplit("/", 1)[-1]
            target = clip(target, width - line.cell_len - cell_len(tool) - 1, mark, keep_end=is_path)
            body = f"{tool} {target}" if target else tool
        line.append(clip(body, width - line.cell_len, mark), style=theme.style("text"))
        yield line


class _Clean:
    """Renders `inner` and makes every piece of text safe. A renderable built by orch itself (the run header, the doctor list)
    still holds text from a plan, a diff or an agent, so nothing is trusted just because it is not a plain string."""

    def __init__(self, inner) -> None:
        self.inner = inner

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        for seg in console.render(self.inner, options):
            yield seg if seg.control or not seg.text else Segment(safe(seg.text), seg.style)


CLEAR_AND_HOME = "\x1b[2J\x1b[H"  # erase the visible screen, then the cursor to the top-left cell; never ESC[3J (scrollback)


def clear_visible_screen() -> None:
    """Clear the visible screen and put the cursor on the top line, so the next thing printed starts there. The scrollback is not
    touched. (prompt_toolkit's own `clear` sends `ESC[0;0H`, which only works because terminals treat 0 as 1.)"""
    output = get_app_session().output
    if type(output).__name__ == "Win32Output":  # the legacy console API has no escape sequences: its own clear is all there is
        clear_terminal()
        return
    output.write_raw(CLEAR_AND_HOME)
    output.flush()


def _terminal_title(text: str) -> None:
    output = get_app_session().output
    output.set_title(text)
    output.flush()


def _write_ansi(s: str) -> None:
    print_formatted_text(ANSI(s), end="")


class ShellConsole:
    def __init__(self, get_theme: Callable[[], Theme], write: Callable[[str], None] | None = None, width: int | None = None,
                 clear: Callable[[], None] | None = None, echo_write: Callable[[str], None] | None = None,
                 transcript: Callable[[], Transcript | None] | None = None, title: Callable[[str], None] | None = None,
                 bell: Callable[[], None] | None = None) -> None:  # fmt: skip
        self._get_theme = get_theme
        self._write = write or _write_ansi
        self._write_echo = echo_write or self._write  # a test can tell the echoed input lines from the output
        self._get_transcript = transcript or (lambda: None)  # what `print`, `line` and `echo` also record
        self._width = width
        self._clear = clear or (lambda: (None if write else clear_visible_screen()))  # with a test's `write` there is no screen to clear
        self._title_write = title or ((lambda text: None) if write else _terminal_title)  # a test's `write` has no terminal to retitle
        self._title: str | None = None
        self._bell = bell or (lambda: None)
        self.bells = 0  # how many times the terminal was asked to ring
        self.log = BlockLog()  # everything shown, as blocks (see blocks.py)
        self.defer = False  # True: text is rendered and recorded now but written at `flush()` (the run controller sets it)
        self._pending: list[tuple[Callable[[str], None], str]] = []

    @property
    def theme(self) -> Theme:
        return self._get_theme()

    @property
    def width(self) -> int:
        return self._width or max(20, shutil.get_terminal_size((100, 24)).columns)

    def render(self, *renderables) -> str:
        """The ANSI (or, without colour, plain) text of the renderables, each on its own line(s). A `str` is untrusted text,
        shown as it is; control characters are made visible in everything."""
        theme = self.theme
        items = [Text(safe(r)) if isinstance(r, str) else r for r in renderables]
        buf = io.StringIO()
        console = Console(
            file=buf, force_terminal=theme.color, color_system="truecolor" if theme.color else None,
            width=self.width,
            markup=False, highlight=False, emoji=False, legacy_windows=False,
        )  # fmt: skip
        for item in items:  # one by one: rich would join several Text objects on one line
            console.print(_Clean(item))
        return buf.getvalue()

    def _show(self, write: Callable[[str], None], text: str) -> None:
        if self.defer:
            self._pending.append((write, text))
        else:
            write(text)

    def bell(self) -> None:
        """Ring the terminal once (a run is waiting for you)."""
        self.bells += 1
        self._bell()

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def flush(self) -> int:
        """Write what was deferred, in order. Returns how many pieces were written."""
        pending, self._pending = self._pending, []
        for write, text in pending:
            write(text)
        return len(pending)

    def print(self, *renderables, role: str | None = None) -> None:
        self.log.add("out", renderables, role=role)
        text = self.render(*renderables)
        self._show(self._write, text)
        t = self._get_transcript()
        if t is not None:
            t.add("out", text)

    def private(self, placeholder: str) -> ContextManager:
        """Text printed inside is shown but not recorded in the transcript; `placeholder` is recorded instead (a diff, a plan)."""
        t = self._get_transcript()
        return t.private(placeholder) if t is not None else nullcontext()

    def _echo_text(self, text: str) -> str:
        theme = self.theme
        t = Text()
        first, *more = safe(text).split("\n")  # a multi-line input: the later lines get the dim continuation mark
        t.append(theme.prompt_mark() + " ", style=theme.style("dim"))
        t.append(first, style=theme.style("text"))
        for row in more:
            t.append("\n" + theme.cont_mark() + " ", style=theme.style("dim"))
            t.append(row, style=theme.style("text"))
        return self.render(Text(""), t)

    def repaint(self, rows: int) -> None:
        """After a resize: clear the visible screen and print again, at the current width and theme, the newest blocks that fit
        in `rows` lines. Reads the BlockLog, so nothing is recorded twice (log, transcript); what was deferred is in the log and
        is dropped. Whole blocks only; a newest block taller than the screen shows its last lines."""
        self._pending = []
        picked: list[str] = []
        used = 0
        for block in reversed(self.log.blocks):
            text = self._echo_text(block.body[0]) if block.kind == "echo" else self.render(*block.body)
            n = text.count("\n")
            if used + n > rows:
                if not picked:
                    picked.append("\n".join(text.split("\n")[-rows - 1 :]))
                break
            picked.append(text)
            used += n
        self._clear()
        for text in reversed(picked):
            self._write(text)

    def echo(self, text: str) -> None:
        """The line the user typed, kept in scrollback after the input box is erased: a blank line, then a dim mark and the text."""
        self.log.add("echo", (text,))
        self._show(self._write_echo, self._echo_text(text))
        tr = self._get_transcript()
        if tr is not None:
            tr.add("echo", text)

    def replay(self, heading: str, lines: list[tuple[str, str]]) -> None:
        """Show an earlier session again, dim: a heading, then its typed lines (with the prompt mark) and output.
        Not recorded: the caller copies what it wants to keep into the new transcript."""
        theme = self.theme
        dim = theme.style("dim")
        rows = [Text(safe(heading), style=dim)]
        for kind, text in lines:
            rows.append(Text(f"{theme.prompt_mark()} {safe(text)}" if kind == "echo" else safe(text), style=dim))
        self.log.add("replay", tuple(rows), recorded=False)
        self._show(self._write, self.render(*rows))

    def demon(self, role: str, text: str) -> None:
        """A line from a demon: its glyph and name in its colour, the text beside them (wrapped text hangs under the text)."""
        theme = self.theme
        head = Text()
        head.append(theme.demon_glyph(role) + " ", style=theme.demon_style(role, bold=True))
        head.append(demon_name(role), style=theme.demon_style(role, bold=True))
        grid = Table.grid(padding=(0, 2))
        grid.add_column(no_wrap=True)
        grid.add_column()
        grid.add_row(head, Text(safe(text), style=theme.style("text")))
        self.log.add("demon", (grid,), recorded=False, role=role)
        self._show(self._write, self.render(grid))  # not recorded: it is what an agent said

    def activity(self, role: str, tool: str, target: str, more: int = 0, *, run_id: str | None = None,
                 call_id: int | None = None) -> None:  # fmt: skip
        """A tool call a demon made, or the "+N more" of a burst. Never written to the transcript."""
        line = _ActivityLine(self._get_theme, role, tool, target, more)
        self.log.add("activity", (line,), recorded=False, role=role, run_id=run_id, call_id=call_id)
        self._show(self._write, self.render(line))

    def aside(self, text: str, attr: str | None = None) -> None:
        """Like `line`, but never written to the transcript: text that came out of an agent's stream."""
        shown = Text(safe(text), style=self.theme.style(attr) if attr else "")
        self.log.add("out", (shown,), recorded=False)
        self._show(self._write, self.render(shown))

    def line(self, text: str, attr: str | None = None, bold: bool = False) -> None:
        """One piece of (possibly multi-line) untrusted text, in a palette colour when `attr` is given."""
        self.print(Text(safe(text), style=self.theme.style(attr, bold) if attr else ""))

    def lines(self, texts: list[str], attr: str | None = None) -> None:
        self.line("\n".join(texts), attr)

    def set_title(self, text: str) -> None:
        """The terminal tab title; written only when it changed, so redraws cost nothing."""
        if text != self._title:
            self._title = text
            self._title_write(text)

    def clear_title(self) -> None:
        """Give the tab its own title back (an empty one)."""
        self._title = ""
        self._title_write("")

    def clear(self) -> None:
        """Clear the screen only: not the history, not the run."""
        self._clear()

    def error(self, message: str) -> None:
        self.line(f"Error: {message}", "error")
