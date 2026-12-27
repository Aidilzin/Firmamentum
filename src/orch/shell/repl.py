"""The shell's loop: read a line, run it, show what a job did meanwhile, and do it again until you leave.

It asks for lines (`box.read` waits) and knows nothing of the terminal or of prompt_toolkit: the box and the console it is given
do the drawing. The box calls `tick` and the stop callbacks only while `read` waits, on the thread that called it, so nothing here
needs a lock: neither when the box is a real one (inline) nor when it stands for a screen on another thread (threads.py)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

from .. import sandbox
from ..adapters import process
from ..gitproc import GitStopped
from .cheatsheet import cheat_sheet
from .controller import RunController
from .dispatch import dispatch, during_run, refusal
from .draw import Drawn
from .parse import parse_line
from .registry import REGISTRY
from .state import ShellSession
from .title import title_state, title_text
from .toolbar import short_run_id
from .types import LeaveNow

if TYPE_CHECKING:
    from .console import ShellConsole
    from .inputbox import InputBox

LEAVE_WAIT_S = 30.0  # how long leaving waits for a stopping run to write its step back
YES_NO = ("y", "yes", "n", "no")
TASK_WORDS = ("r", "run", "p", "plan", "n", "no")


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


class ShellLoop:
    def __init__(self, shell: ShellSession, console: ShellConsole, box: InputBox) -> None:
        self.shell, self.console, self.box = shell, console, box
        self.controller = RunController(console, shell)
        self.commands = 0
        self.exit_code = 0
        self.on_line: Callable[[str], None] = lambda text: None  # a line starts to run ("": it is done)
        self.say_farewell: Callable[[str], None] = lambda text: console.line(text, "dim")  # the closing line
        self.counts_presses = True  # False: another thread reads the keys and counts the Ctrl-C presses
        self._told_serial = -1  # the job whose held queue was already mentioned
        shell.controller = self.controller
        shell.choose = self.choose
        box.console = console
        box.pump = self.tick
        box.notify = lambda text: console.line(text, "warning")
        box.show_sheet = lambda: console.print(Drawn(lambda theme, width: cheat_sheet(theme)))
        box.on_stop = self.controller.stop
        box.on_interrupt = self.controller.press
        box.pull_back = self.controller.pop_last
        box.drain_ready = self.queue_ready

    # ---- the loop ----
    def run(self) -> int:
        """Until you leave. Returns the exit code."""
        while True:
            if self.tick():  # a job that worked while a command ran: show it before the next box opens
                self.box.after_job()
            self.console.flush()
            if not self.drain_queue():
                break
            self.retitle()
            try:
                text = self._read()
            except KeyboardInterrupt:  # Ctrl-C clears the line
                continue
            except LeaveNow:  # the third Ctrl-C during a run
                self.leave_now()
                break
            except EOFError:  # Ctrl-D
                if self.confirm_leave():
                    break
                continue
            if text.strip():
                self.console.echo(text)
            if not self.run_line(text):
                break
            self.console.flush()
            self.shell.invalidate()  # a command may have changed the run, the tokens or the cooldowns
            self.shell.record_run()
        self.box.close()
        if self._titles():
            self.console.clear_title()
        self.shell.close_transcript()  # before the closing line, which is not part of the session
        self.say_farewell(farewell_text(self.shell, self.commands))  # one quiet line instead of clearing the screen
        return self.exit_code

    def _read(self) -> str:
        """One logical line: a line ending in a backslash continues on the next line."""
        parts = [self.box.read()]
        while parts[-1].rstrip().endswith("\\"):
            parts[-1] = parts[-1].rstrip()[:-1].rstrip()
            parts.append(self.box.read(".." if self.shell.session.theme.ascii else "…"))
        return " ".join(p for p in parts if p)

    def tick(self) -> bool:
        """Show what the job produced since the last call. True when it has just ended."""
        was_active = self.controller.active
        self.controller.pump()
        self.retitle()
        return was_active and not self.controller.active

    def _titles(self) -> bool:
        cfg = self.shell.session.config_or_none
        return cfg is None or cfg.ui.tab_title

    def retitle(self) -> None:
        if self._titles():
            self.console.set_title(title_text(self.shell.repo_label(), title_state(self.shell), self.shell.session.theme))

    # ---- lines ----
    def run_line(self, text: str) -> bool:
        """One logical line, as typed or as queued. False means leave the shell."""
        controller, console = self.controller, self.console
        parsed = parse_line(text, REGISTRY)
        how = during_run(parsed) if controller.active else "now"
        if how == "queue":
            place = controller.enqueue(text)
            console.line(lambda theme: f"{theme.sym('star_pending')} queued {place}: {text}", "dim")
            return True  # not counted yet: it is a command when it runs
        if text.strip():
            self.commands += 1
        if how == "refuse":
            console.line(refusal(parsed.name), "warning")
            return True
        self.on_line(text)
        try:
            if not dispatch(self.shell, parsed, console, self.confirm) and self.confirm_leave():
                return False
        except KeyboardInterrupt as e:
            if self.counts_presses and controller.active and controller.press() >= 3:  # a command was running when Ctrl-C came
                self.leave_now()
                return False
            if isinstance(e, GitStopped):
                console.line(str(e), "warning")
            console.line("interrupted", "warning")
        finally:
            self.on_line("")
        return True

    def queue_ready(self) -> bool:
        """Queued lines need the loop: it runs them, or says once per job that they were held."""
        c = self.controller
        return bool(c.queue) and not c.active and (c.drain_ready or self._told_serial != c.serial)

    def drain_queue(self) -> bool:
        """Run the lines typed during a job, in order; stop at the first that starts a job. False means leave the shell."""
        controller = self.controller
        if controller.queue and not controller.active and controller.stopped_by_you:
            if self._told_serial == controller.serial:
                return True  # said once for this job; the lines stay queued until you take them back or the next job ends
            self._told_serial = controller.serial
            n = len(controller.queue)
            lines, them = ("lines", "them") if n != 1 else ("line", "it")
            self.console.line(lambda theme: f"{n} queued {lines} not run (you stopped the run); {'up' if theme.ascii else '↑'} brings {them} back.", "warning")
            return True
        while controller.drain_ready:
            text = controller.queue.pop(0)
            self.console.echo(text)
            if not self.run_line(text):
                return False
            self.console.flush()
        return True

    # ---- questions ----
    def _ask(self, question: str, words: tuple[str, ...]) -> str:
        """The answer in lower case; Ctrl-C and Ctrl-D give "", which is No. The box is gone afterwards, so the question and the
        answer are printed; an answer that is none of `words` is shown as `?`."""
        try:
            answer = self.box.read(plain=True, title=question).strip().lower()
        except (KeyboardInterrupt, EOFError):
            return ""
        shown = answer if answer in words else ("?" if answer else "")
        self.console.line(f"{question} {shown}", "dim")
        return answer

    def confirm(self, question: str) -> bool:
        return self._ask(f"{question} [y/N]", YES_NO) in ("y", "yes")

    def choose(self, question: str) -> str:
        return self._ask(question, TASK_WORDS)

    # ---- leaving ----
    def confirm_leave(self) -> bool:
        """Leaving while a run works asks first; Yes stops the run (its finished steps are kept) and waits for it to end."""
        controller = self.controller
        if not controller.active:
            return True
        leave = self.confirm("A run is working. Stop it and leave?")
        if not controller.active:  # it ended while the question was open; the answer still counts
            self.console.line("The run has already ended.", "dim")
            return leave
        if not leave:
            return False
        controller.stop()
        end = time.monotonic() + LEAVE_WAIT_S
        while controller.active and time.monotonic() < end:
            controller.wait(0.1)
            controller.pump()
            self.console.flush()
        if controller.active:
            self.console.line("The run is still stopping. It will show as `executing (stale)`; /resume continues it.", "warning")
        return True

    def leave_now(self) -> None:
        """The third Ctrl-C: kill every child process tree, give the worker a moment to write the step back, and go."""
        self.exit_code = 130
        killed = process.kill_all_live()
        self.controller.wait(5.0)
        self.controller.pump()
        self.console.flush()
        gone = sandbox.sweep_mine(lambda m: self.console.line(m, "warning"))  # killing the docker CLI leaves its container running
        self.console.line("Left at once" + (f" ({killed} process tree{'s' if killed != 1 else ''} killed)" if killed else "") +
                          (f", {len(gone)} sandbox container{'s' if len(gone) != 1 else ''} removed" if gone else "") +
                          ". /resume continues the run.", "warning")  # fmt: skip
