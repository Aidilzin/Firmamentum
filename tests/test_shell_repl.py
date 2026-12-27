"""ShellLoop with a scripted box: no terminal, no prompt_toolkit and no typing thread."""

import threading

import pytest
from shell_helpers import make_session, rig, type_into_box

from orch.shell.console import ShellConsole
from orch.shell.controller import Job
from orch.shell.repl import ShellLoop


class ScriptedBox:
    """Gives the loop the next line each time it asks. A step is a line, or a function that is called and returns the line."""

    def __init__(self, *steps):
        self.steps, self.questions = list(steps), []

    def read(self, mark=None, *, title="", plain=False):
        if plain:
            self.questions.append(title)
        step = self.steps.pop(0)
        return step() if callable(step) else step

    def after_job(self):
        pass

    def close(self):
        pass


def with_a_job(tmp_path, *steps):
    """A loop whose first line starts a job. `end` finishes the job, as a box that ticks while it waits would see it, and gives `line`."""
    r = rig(tmp_path)
    box = ScriptedBox()
    loop = ShellLoop(r.shell, r.console, box)
    release = threading.Event()

    def start():
        loop.controller.start(Job("ask", lambda ctx: release.wait(10)))
        return ""

    def end(line):
        def step():
            release.set()
            assert loop.controller.wait(5) and loop.tick()
            return line

        return step

    box.steps = [start, *(end(s[0]) if isinstance(s, tuple) else s for s in steps)]
    return r, box, loop


@pytest.mark.parametrize("answer, steps", [("y", []), ("n", ["/exit"])], ids=["yes leaves", "no stays"])
def test_when_the_run_ends_under_the_leave_question_it_says_so_and_the_answer_counts(tmp_path, answer, steps):
    r, box, loop = with_a_job(tmp_path, "/runs", "/exit", (answer,), *steps)
    assert loop.run() == 0 and box.steps == []
    assert box.questions == ["A run is working. Stop it and leave? [y/N]"]
    assert r.said.count("The run has already ended.") == 1
    assert ("(no runs)" in r.said) == (answer == "n")  # the queued line runs only when you stay


def test_a_question_stays_open_when_a_job_ends_with_lines_queued(tmp_path):
    def setup(box, shell):
        box.console = ShellConsole(lambda: shell.session.theme, write=lambda text: None, width=80)
        box.drain_ready = lambda: True  # the job has ended and a line waits

    result, _, _ = type_into_box(make_session(tmp_path), "", final="y\r", plain=True, setup=setup)
    assert result == "y"


def test_a_queued_line_is_one_command_and_counts_when_it_runs(tmp_path):
    r, _, loop = with_a_job(tmp_path, "/runs", ("",), "/exit")
    loop.run()
    assert "queued 1: /runs" in r.said and "(no runs)" in r.said and "closed | 2 commands\n" in r.said


def test_a_queued_line_taken_back_and_never_run_does_not_count(tmp_path):
    r, box, loop = with_a_job(tmp_path, "/runs")
    box.steps += [lambda: loop.controller.pop_last() and "", "/exit", "y"]
    loop.run()
    assert "(no runs)" not in r.said and "closed | 1 command\n" in r.said
