"""The prompt loop. Input and output are injectable so tests can drive it with a pipe and no terminal."""

from __future__ import annotations

import time
from typing import Callable

from prompt_toolkit.application import create_app_session
from prompt_toolkit.application.current import get_app_session
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout

from .. import doctor, sandbox, termbg
from ..session import Session
from .complete import OrchCompleter
from .cheatsheet import cheat_sheet
from .console import ShellConsole
from .dispatch import dispatch, during_run, refusal
from .inputbox import InputBox, LeaveNow, REPAINT_RESERVE
from . import resume as resume_mod
from .parse import parse_line
from .registry import REGISTRY
from .state import ShellSession
from ..adapters import process
from .controller import RunController
from .title import title_state, title_text
from .toolbar import short_run_id
from .types import Confirm
from .welcome import welcome_card, welcome_data

MAX_HISTORY = 5000
LEAVE_WAIT_S = 30.0  # how long leaving waits for a stopping run to write its step back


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


def _show_resumed(shell: ShellSession, console: ShellConsole, resume: resume_mod.Resume) -> None:
    """The notice, then the last lines of the earlier session shown again and copied into the new transcript."""
    if resume.notice:
        console.replay(resume.notice, [])  # not recorded: it says what was picked, it is not part of the session
    saved = resume.saved
    if saved is None:
        return
    when = saved.started.astimezone().strftime("%d %b %H:%M")
    rule = shell.session.theme.sym("line") * 2
    heading = f"{rule} resumed: session of {when}, repo {saved.repo}, last {len(saved.lines)} lines {rule}"
    console.replay(heading, saved.lines)
    t = shell.transcript
    if t is not None:  # carried forward, so the session after this one can still see them
        t.add("mark", f"resumed: session of {when}")
        for kind, text in saved.lines:
            t.add(kind, text)


def farewell_text(shell: ShellSession, commands: int) -> str:
    """`orch closed · 3 commands · last run <short id> <status>`; the run part only when the shell knows a run."""
    dot = shell.session.theme.dot
    text = f"orch closed {dot} {commands} command{'' if commands == 1 else 's'}"
    if shell.run_id:
        shell.invalidate()
        text += f" {dot} last run {short_run_id(shell.run_id)}"  # the short id of the status bar
        if shell.glance().run_status:
            text += f" {shell.glance().run_status}"
    return text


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


def ring() -> None:
    """Ask the real terminal for its bell, once."""
    out = get_app_session().output
    out.bell()
    out.flush()


def run_shell(session: Session, *, input=None, output=None, write: Callable[[str], None] | None = None, show_home: bool = True,
              echo_write: Callable[[str], None] | None = None, clear: Callable[[], None] | None = None,
              detect: Callable[[], str | None] | None = None, continue_session: bool = False,
              title_write: Callable[[str], None] | None = None, get_adapter: Callable[[str], object] | None = None, bell: Callable[[], None] | None = None,
              reap: Callable[[], list[str]] | None = None) -> int:  # fmt: skip
    shell = ShellSession(session)
    if reap is None and input is None and output is None:
        reap = lambda: reap_orphans(session)  # noqa: E731 - the real terminal; tests inject theirs and never reach Docker
    if get_adapter is not None:
        shell.get_adapter = get_adapter
    if detect is None and input is None and output is None and termbg.usable(session.env):
        detect = termbg.detect_background  # the real terminal: ask it (tests inject `input` and never ask)
    if detect is not None:
        session.set_background(detect())  # before the card and the box, so the theme is final from the first line
    console = ShellConsole(lambda: session.theme, write=write, echo_write=echo_write, clear=clear, transcript=lambda: shell.transcript, title=title_write, bell=bell or (ring if write is None else None))
    resume = resume_mod.choose(shell) if continue_session else None  # may move the shell to another repo and run
    commands = 0
    # the app session carries the injected input and output to the input box and to patch_stdout alike
    with create_app_session(input=input, output=output), patch_stdout(raw=True):
        if show_home:
            cfg = session.config_or_none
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
        box = InputBox(shell, CappedFileHistory(shell.history_path), OrchCompleter(shell))
        controller = RunController(console, shell)
        shell.controller = controller
        def retitle() -> None:
            cfg = session.config_or_none
            if cfg is None or cfg.ui.tab_title:
                console.set_title(title_text(shell.repo_label(), title_state(shell), session.theme))

        def pump_job(*, in_box: bool) -> bool:
            """Pump the controller and retitle. When a job ends, reset any pending resize debounce:
            inside the box return True so `_tick` repaints via `in_terminal`; outside, repaint now."""
            was_active = controller.active
            controller.pump()
            retitle()
            if was_active and not controller.active and box.resize.reset():
                if in_box:
                    return True
                rows = get_app_session().output.get_size().rows
                console.repaint(max(1, rows - REPAINT_RESERVE))
            return False

        box.console = console
        box.pump = lambda: pump_job(in_box=True)
        box.notify = lambda text: console.line(text, "warning")
        box.show_sheet = lambda: console.print(cheat_sheet(session.theme))

        def confirm(question: str) -> bool:
            try:
                answer = box.read(plain=True, title=f"{question} [y/N]").strip()
            except (KeyboardInterrupt, EOFError):
                return False  # the default is No
            shown = answer.lower() if answer.lower() in ("y", "yes", "n", "no") else ("?" if answer else "")  # only a yes or no is kept
            console.line(f"{question} [y/N] {shown}", "dim")  # the box is erased; keep the question and the answer in scrollback
            return answer.lower() in ("y", "yes")

        def choose(question: str) -> str:
            try:
                answer = box.read(plain=True, title=question).strip().lower()
            except (KeyboardInterrupt, EOFError):
                return ""  # the default is No
            shown = answer if answer in ("r", "run", "p", "plan", "n", "no") else ("?" if answer else "")
            console.line(f"{question} {shown}", "dim")
            return answer

        shell.choose = choose
        box.job_active = lambda: controller.active
        box.on_stop = controller.stop
        box.on_interrupt = controller.press
        box.pull_back = controller.pop_last
        box.queue_waits = lambda: bool(controller.queue)
        box.drain_ready = lambda: bool(controller.queue) and not controller.active and (controller.drain_ready or told_serial != controller.serial)  # the loop runs them, or says they were held

        def confirm_leave() -> bool:
            """Leaving while a run works asks first; Yes stops the run (its finished steps are kept) and waits for it to end."""
            if not controller.active:
                return True
            if not confirm("A run is working. Stop it and leave?"):
                return False
            controller.stop()
            end = time.monotonic() + LEAVE_WAIT_S
            while controller.active and time.monotonic() < end:
                controller.wait(0.1)
                controller.pump()
                console.flush()
            if controller.active:
                console.line("The run is still stopping. It will show as `executing (stale)`; /resume continues it.", "warning")
            return True

        def leave_now() -> None:
            """The third Ctrl-C: kill every child process tree, give the worker a moment to write the step back, and go."""
            killed = process.kill_all_live()
            controller.wait(5.0)
            controller.pump()
            console.flush()
            gone = sandbox.sweep_mine(lambda m: console.line(m, "warning"))  # killing the docker CLI leaves its container running
            console.line("Left at once" + (f" ({killed} process tree{'s' if killed != 1 else ''} killed)" if killed else "") +
                         (f", {len(gone)} sandbox container{'s' if len(gone) != 1 else ''} removed" if gone else "") +
                         ". /resume continues the run.", "warning")  # fmt: skip

        exit_code = 0
        told_serial = -1

        def run_line(text: str) -> bool:
            """One logical line, as typed or as queued. False means leave the shell."""
            nonlocal commands, exit_code
            if text.strip():
                commands += 1
            parsed = parse_line(text, REGISTRY)
            if controller.active:
                how = during_run(parsed)
                if how == "queue":
                    place = controller.enqueue(text)
                    console.line(f"{shell.session.theme.sym('star_pending')} queued {place}: {text}", "dim")
                    return True
                if how == "refuse":
                    console.line(refusal(parsed.name), "warning")
                    return True
            try:
                if not dispatch(shell, parsed, console, confirm) and confirm_leave():
                    return False
            except KeyboardInterrupt:
                if controller.active and controller.press() >= 3:  # a command was running when Ctrl-C came
                    leave_now()
                    exit_code = 130
                    return False
                console.line("interrupted", "warning")
            return True

        def drain_queue() -> bool:
            """Run the lines typed during a job, in order; stop at the first that starts a job. False means leave the shell."""
            nonlocal told_serial
            if controller.queue and not controller.active and controller.stopped_by_you:
                if told_serial == controller.serial:
                    return True  # said once for this job; the lines stay queued until you take them back or the next job ends
                told_serial = controller.serial
                n = len(controller.queue)
                console.line(f"{n} queued line{'s' if n != 1 else ''} not run (you stopped the run); {'up' if shell.session.theme.ascii else '↑'} brings {'them' if n != 1 else 'it'} back.", "warning")
                return True
            while controller.drain_ready:
                text = controller.queue.pop(0)
                console.echo(text)
                if not run_line(text):
                    return False
                console.flush()
            return True

        while True:
            pump_job(in_box=False)  # a job that worked while a command ran: show it before the next box opens
            console.flush()
            if not drain_queue():
                break
            retitle()
            try:
                text = _read(box)
            except KeyboardInterrupt:  # Ctrl-C clears the line
                continue
            except LeaveNow:  # the third Ctrl-C during a run
                leave_now()
                exit_code = 130
                break
            except EOFError:  # Ctrl-D
                if confirm_leave():
                    break
                continue
            if text.strip():
                console.echo(text)
            if not run_line(text):
                break
            console.flush()
            shell.invalidate()  # a command may have changed the run, the tokens or the cooldowns
            shell.record_run()
        box.resize.reset()  # leaving the shell: discard any pending debounce without clearing the screen
        cfg = session.config_or_none
        if cfg is None or cfg.ui.tab_title:
            console.clear_title()
        shell.close_transcript()  # before the closing line, which is not part of the session
        console.line(farewell_text(shell, commands), "dim")  # one quiet line instead of clearing the screen
    return exit_code
