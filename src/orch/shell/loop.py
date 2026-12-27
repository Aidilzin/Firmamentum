"""Opening the shell: the terminal session, the welcome card and the resumed session; `ShellLoop` (repl.py) does the rest.
Input and output are injectable so tests can drive it with a pipe and no terminal."""

from __future__ import annotations

from typing import Callable

from prompt_toolkit.application import create_app_session
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout

from .. import doctor, termbg
from ..session import Session
from .complete import OrchCompleter
from .console import ShellConsole
from .draw import Drawn
from .inputbox import InputBox
from .repl import ShellLoop
from . import resume as resume_mod
from .state import ShellSession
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


def _show_welcome(shell: ShellSession, console: ShellConsole) -> None:
    data = welcome_data(shell)
    console.print(Drawn(lambda theme, width: welcome_card(data, theme, width)))


def _show_resumed(shell: ShellSession, console: ShellConsole, resume: resume_mod.Resume) -> None:
    """The notice, then the last lines of the earlier session shown again and copied into the new transcript."""
    if resume.notice:
        console.replay(resume.notice, [])  # not recorded: it says what was picked, it is not part of the session
    saved = resume.saved
    if saved is None:
        return
    when = saved.started.astimezone().strftime("%d %b %H:%M")
    said = f"resumed: session of {when}, repo {saved.repo}, last {len(saved.lines)} lines"
    console.replay(lambda theme: f"{theme.sym('line') * 2} {said} {theme.sym('line') * 2}", saved.lines)
    t = shell.transcript
    if t is not None:  # carried forward, so the session after this one can still see them
        t.add("mark", f"resumed: session of {when}")
        for kind, text in saved.lines:
            t.add(kind, text)


def reap_orphans(session: Session) -> list[str]:
    """At launch: remove sandbox containers whose run is not executing or whose orch process is gone, and say so, one line each.
    Silent and free for a config with no docker repo; never raises."""
    try:
        cfg = session.config_or_none
        if cfg is None or not any(r.sandbox == "docker" for r in cfg.repos.values()):
            return []
        reaped, _ = doctor.sweep_orphans(doctor.Context(), cfg)
        return [doctor.orphan_line(o, ok) for o, ok in reaped]
    except Exception:  # noqa: BLE001 - housekeeping must never stop the shell from opening
        return []


def _begin(shell: ShellSession, console: ShellConsole, resume: resume_mod.Resume | None, show_home: bool, reap: Callable[[], list[str]] | None) -> None:
    """What the shell shows before the first line is read."""
    if show_home:
        cfg = shell.session.config_or_none
        if cfg is None or cfg.ui.clear_on_start:
            console.clear()  # the visible screen only, so the card starts at the top and the scrollback stays
        _show_welcome(shell, console)
        warning = shell.background_warning()
        if warning:
            console.line(warning, "warning")
    shell.start_transcript()
    if resume is not None:
        _show_resumed(shell, console, resume)
    for line in (reap() if reap else []):
        console.line(line, "dim")


def run_shell(session: Session, *, input=None, output=None, write: Callable[[str], None] | None = None, show_home: bool = True,
              echo_write: Callable[[str], None] | None = None, clear: Callable[[], None] | None = None,
              detect: Callable[[], str | None] | None = None, continue_session: bool = False,
              title_write: Callable[[str], None] | None = None, get_adapter: Callable[[str], object] | None = None, bell: Callable[[], None] | None = None,
              reap: Callable[[], list[str]] | None = None, full: bool = False, why_not: str = "") -> int:  # fmt: skip
    """The shell until you leave; returns the exit code. `full` gives it a screen of its own (fullscreen.py); when that cannot start,
    the shell opens inline and says why. `why_not` is the reason when that was clear before."""
    shell = ShellSession(session)
    if reap is None and input is None and output is None:
        reap = lambda: reap_orphans(session)  # noqa: E731 - the real terminal; tests inject theirs and never reach Docker
    if get_adapter is not None:
        shell.get_adapter = get_adapter
    if detect is None and input is None and output is None and termbg.usable(session.env):
        detect = termbg.detect_background  # the real terminal: ask it (tests inject `input` and never ask)
    if detect is not None:
        session.set_background(detect())  # before the card and the box, so the theme is final from the first line
    resume = resume_mod.choose(shell) if continue_session else None  # may move the shell to another repo and run
    if full:
        from .fullscreen import NoFullScreen, run_full

        try:
            return run_full(shell, lambda console: _begin(shell, console, resume, show_home, reap), CappedFileHistory(shell.history_path),
                            input=input, output=output)  # fmt: skip
        except NoFullScreen as e:
            why_not = str(e)
    console = ShellConsole(lambda: session.theme, write=write, echo_write=echo_write, clear=clear, transcript=lambda: shell.transcript, title=title_write, bell=bell)
    # the app session carries the injected input and output to the input box and to patch_stdout alike
    with create_app_session(input=input, output=output), patch_stdout(raw=True):
        _begin(shell, console, resume, show_home, reap)
        if why_not:
            console.line(f"Full-screen mode could not start ({why_not}); this is inline mode.", "dim")
        box = InputBox(shell, CappedFileHistory(shell.history_path), OrchCompleter(shell))
        return ShellLoop(shell, console, box).run()
