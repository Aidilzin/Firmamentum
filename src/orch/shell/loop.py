"""The prompt loop. Input and output are injectable so tests can drive it with a pipe and no terminal."""

from __future__ import annotations

from typing import Callable

from prompt_toolkit.application import create_app_session
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout

from ..session import Session
from .complete import OrchCompleter
from .console import ShellConsole
from .dispatch import dispatch
from .inputbox import InputBox
from .parse import parse_line
from .registry import REGISTRY
from .state import ShellSession
from .types import Confirm
from .welcome import welcome_card, welcome_data

MAX_HISTORY = 5000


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


def handle_line(shell: ShellSession, text: str, console: ShellConsole, confirm: Confirm = lambda question: False) -> bool:
    """Run one logical input line. False means leave the shell."""
    return dispatch(shell, parse_line(text, REGISTRY), console, confirm)


def _read(box: InputBox) -> str:
    """One logical line: a line ending in a backslash continues on the next line."""
    parts = [box.read()]
    while parts[-1].rstrip().endswith("\\"):
        parts[-1] = parts[-1].rstrip()[:-1].rstrip()
        parts.append(box.read(".." if box.theme.ascii else "…"))
    return " ".join(p for p in parts if p)


def _show_welcome(shell: ShellSession, console: ShellConsole) -> None:
    console.print(welcome_card(welcome_data(shell), shell.session.theme, console.width))


def run_shell(session: Session, *, input=None, output=None, write: Callable[[str], None] | None = None, show_home: bool = True,
              echo_write: Callable[[str], None] | None = None) -> int:  # fmt: skip
    shell = ShellSession(session)
    console = ShellConsole(lambda: session.theme, write=write, echo_write=echo_write)
    if show_home:
        _show_welcome(shell, console)
    # the app session carries the injected input and output to the input box and to patch_stdout alike
    with create_app_session(input=input, output=output), patch_stdout(raw=True):
        box = InputBox(shell, CappedFileHistory(shell.history_path), OrchCompleter(shell))

        def confirm(question: str) -> bool:
            try:
                answer = box.read(plain=True, title=f"{question} [y/N]").strip()
            except (KeyboardInterrupt, EOFError):
                return False  # the default is No
            console.line(f"{question} [y/N] {answer}", "dim")  # the box is erased; keep the question and the answer in scrollback
            return answer.lower() in ("y", "yes")

        while True:
            try:
                text = _read(box)
            except KeyboardInterrupt:  # Ctrl-C clears the line
                continue
            except EOFError:  # Ctrl-D
                break
            if text.strip():
                console.echo(text)
            try:
                if not handle_line(shell, text, console, confirm):
                    break
            except KeyboardInterrupt:
                console.line("interrupted", "warning")
            shell.invalidate()  # a command may have changed the run, the tokens or the cooldowns
    return 0
