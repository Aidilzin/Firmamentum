"""The prompt loop. Input and output are injectable so tests can drive it with a pipe and no terminal."""

from __future__ import annotations

from typing import Callable

from prompt_toolkit import PromptSession
from prompt_toolkit.application import create_app_session
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout

from .. import home as home_mod
from ..session import Session
from .console import ShellConsole
from .state import ShellSession
from .toolbar import TOOLBAR_STYLE, toolbar_text

MAX_HISTORY = 5000
HELP = """\
/help   this list
/exit   leave the shell (also /quit and Ctrl-D)

Ctrl-C clears the line you are typing."""


class CappedFileHistory(FileHistory):
    """FileHistory that keeps only the newest `max_entries` lines; it trims the file once, when it is opened."""

    def __init__(self, filename, max_entries: int = MAX_HISTORY) -> None:
        super().__init__(str(filename))
        self.max_entries = max_entries
        self._trim()

    def _trim(self) -> None:
        entries = list(super().load_history_strings())  # newest first
        if len(entries) <= self.max_entries:
            return
        with open(self.filename, "wb") as f:
            for entry in reversed(entries[: self.max_entries]):  # the file is oldest first
                f.write(b"\n# trimmed\n")
                for line in entry.split("\n"):
                    f.write(("+" + line + "\n").encode("utf-8"))


def prompt_message(shell: ShellSession) -> list[tuple[str, str]]:
    glyph = shell.session.theme.demon_glyph("planner")
    return [("", f"{glyph} orch {shell.repo_label()} › ")]


def handle_line(shell: ShellSession, text: str, console: ShellConsole) -> bool:
    """Run one logical input line. False means leave the shell."""
    text = text.strip()
    if not text:
        return True
    if text in ("/exit", "/quit"):
        return False
    if text == "/help":
        console.line(HELP)
    elif text.startswith("/"):
        console.line(f"Unknown command: {text.split()[0]}. Try /help.", "warning")
    else:
        console.line("Running a task from the shell comes in a later step. Use /help.", "warning")
    return True


def _read(ps: PromptSession, shell: ShellSession) -> str:
    """One logical line: a line ending in a backslash continues on the next line."""
    parts = [ps.prompt(prompt_message(shell))]
    while parts[-1].rstrip().endswith("\\"):
        parts[-1] = parts[-1].rstrip()[:-1].rstrip()
        parts.append(ps.prompt([("", "  … ")]))
    return " ".join(p for p in parts if p)


def _show_home(session: Session, console: ShellConsole) -> None:
    data = home_mod.build_home(session.config_or_none, session.db_path, config_error=session.config_error)
    console.print(*home_mod.render_home(data, session.theme, shell=True))


def run_shell(session: Session, *, input=None, output=None, write: Callable[[str], None] | None = None, show_home: bool = True) -> int:
    shell = ShellSession(session)
    console = ShellConsole(lambda: session.theme, write=write)
    if show_home:
        _show_home(session, console)
    # the app session carries the injected input and output to PromptSession and to patch_stdout alike
    with create_app_session(input=input, output=output), patch_stdout(raw=True):
        ps = PromptSession(
            history=CappedFileHistory(shell.history_path),
            bottom_toolbar=lambda: toolbar_text(shell.glance(), session.theme),
            style=TOOLBAR_STYLE,
        )
        while True:
            try:
                text = _read(ps, shell)
            except KeyboardInterrupt:  # Ctrl-C clears the line
                continue
            except EOFError:  # Ctrl-D
                break
            try:
                if not handle_line(shell, text, console):
                    break
            except KeyboardInterrupt:
                console.line("interrupted", "warning")
            shell.invalidate()  # a command may have changed the run, the tokens or the cooldowns
    return 0
