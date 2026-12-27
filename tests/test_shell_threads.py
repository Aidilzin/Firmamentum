"""The shell loop on its own thread (threads.py): what the screen may send, what it sees, and what happens when the loop is busy, stuck or
dead. The real `ShellLoop` and controller, no terminal."""

import sys
import threading
import time

import pytest

from orch.adapters import process
from orch.shell import dispatch, repl
from orch.shell.console import ShellConsole
from orch.shell.controller import Job
from orch.shell.repl import ShellLoop
from orch.shell.state import ShellSession
from orch.shell.threads import SILENT_S, Answer, Key, Line, LoopThread, RemoteBox, Requeue, Say, Stray
from orch.shell.types import LeaveNow
from shell_helpers import make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


@pytest.fixture(autouse=True)
def no_version_calls(monkeypatch):
    """`/version` asks the installed CLIs for theirs; these tests use it only as a quick command."""
    monkeypatch.setattr("orch.versions.cli_version", lambda name: "0.0-test")


def until(what, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.01)
    raise AssertionError(f"never: {what}")


class Rig:
    def __init__(self, tmp_path, work=None):
        self.said, self.farewell, self.given = [], [], []
        self.shell = ShellSession(make_session(tmp_path))
        self.console = ShellConsole(lambda: self.shell.session.theme, write=self.said.append)
        self.box = RemoteBox(self.shell)
        self.box.give_back = self.given.append
        self.loop = ShellLoop(self.shell, self.console, self.box)
        self.loop.on_line, self.loop.say_farewell, self.loop.counts_presses = self.box.started, self.farewell.append, False
        self.thread = LoopThread(self.box, work or self.loop.run)
        self.thread.start()

    @property
    def text(self):
        return "".join(self.said)

    def say(self, *messages):
        for m in messages:
            self.box.post(Line(m) if isinstance(m, str) else m)

    def question(self):
        return until(lambda: self.box.view.prompt if self.box.view.prompt and self.box.view.prompt.plain else None)

    def job(self, work):
        """Start a job from the loop thread, as a command would."""
        self.loop.controller.start(Job("run", work))


@pytest.fixture
def rig(tmp_path):
    made = []

    def start(**kw):
        made.append(Rig(tmp_path, **kw))
        return made[-1]

    yield start
    for r in made:
        r.box.post(Key("end"))
        r.box.post(Line("/exit"))


def test_lines_run_in_order_and_leaving_ends_the_thread(rig):
    r = rig()
    r.say("/repo", "/exit")
    assert r.thread.ended.wait(10) and r.thread.error is None and r.thread.code == 0
    assert "demo" in r.text and "orch closed" not in r.text  # the closing line is for after the old screen is back
    assert r.farewell == ["orch closed | 2 commands"]


def test_only_the_loop_thread_asks_the_session(rig, monkeypatch):
    askers = set()
    real = ShellSession.box_state
    monkeypatch.setattr(ShellSession, "box_state", lambda self: askers.add(threading.current_thread().name) or real(self))
    r = rig()
    askers.clear()  # the first record is made before the thread starts
    r.say("/theme light", "/exit")
    assert r.thread.ended.wait(10) and askers == {"orch-loop"}


def test_the_view_follows_the_theme_and_is_replaced_whole(rig):
    r = rig()
    before = until(lambda: r.box.view if r.box.view.prompt else None)
    r.say("/theme light")
    until(lambda: r.box.view.box.theme.name == "light")
    assert before.box.theme.name == "dark" and r.box.view is not before


def test_a_line_typed_before_a_question_never_answers_it(rig, monkeypatch):
    answers = []

    def handler(shell, cmd, console, confirm):
        gate.wait(5)
        answers.append(confirm("Remove it?"))
        return True

    gate = threading.Event()
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "version", handler)
    r = rig()
    r.say("/version", "y", Answer(99, "y"))  # both are in the mail before the question is on the screen
    gate.set()
    q = r.question()
    time.sleep(0.3)
    assert answers == [] and "Remove it?" in q.title
    r.say(Answer(q.id - 1, "y"), Answer(q.id, "n"))
    until(lambda: answers == [False])


def test_ctrl_c_and_a_late_ctrl_d_answer_a_question_with_no(rig, monkeypatch):
    answers = []
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "version", lambda shell, cmd, console, confirm: answers.append(confirm("Sure?")) or True)
    r = rig()
    r.say("/version")
    r.say(Answer(r.question().id, None))
    until(lambda: answers == [False])
    r.say("/version")
    r.question()
    r.say(Key("end"))
    until(lambda: answers == [False, False])
    assert not r.thread.ended.is_set()  # it did not leave


def test_a_command_that_works_is_named_and_the_loop_is_not_called_stuck(rig, monkeypatch):
    gate = threading.Event()
    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "doctor", lambda *a: gate.wait(10))
    r = rig()
    until(lambda: r.box.view.prompt)
    r.say("/doctor")
    busy = until(lambda: r.box.view.busy)
    assert busy.text == "running /doctor" and r.box.view.prompt is None
    assert r.thread.stuck_for(time.monotonic() + 60) is None
    gate.set()
    until(lambda: r.box.view.prompt and r.box.view.busy is None)


def test_no_sign_of_life_without_a_command_is_reported(rig, monkeypatch):
    gate = threading.Event()
    r = rig()
    until(lambda: r.box.view.prompt)
    assert r.thread.stuck_for(time.monotonic()) is None
    monkeypatch.setattr(r.loop.controller, "pump", lambda: gate.wait(10) and 0)
    time.sleep(0.3)
    assert r.thread.stuck_for(r.box.beat + SILENT_S - 0.1) is None
    assert r.thread.stuck_for(r.box.beat + 5) == pytest.approx(5)
    monkeypatch.undo()
    gate.set()


def test_an_error_in_the_loop_is_kept_for_the_main_thread(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(repl, "parse_line", lambda *a: 1 / 0)
    r.say("/help")
    assert r.thread.ended.wait(10) and isinstance(r.thread.error, ZeroDivisionError)


def test_the_job_is_pumped_while_the_loop_waits_and_queued_lines_run_after_it(rig):
    r = rig()
    gate = threading.Event()
    until(lambda: r.box.view.prompt)
    r.job(lambda ctx: (ctx.log("from the worker"), gate.wait(10)))
    until(lambda: "from the worker" in r.text and r.box.view.box.job_active)
    r.say("/version", "/runs")
    until(lambda: "queued 2: /runs" in r.text and r.box.view.box.queue_waits)
    r.say(Key("pull_back"))
    until(lambda: r.given == ["/runs"])
    r.say(Requeue("/runs"))
    until(lambda: len(r.loop.controller.queue) == 2)
    gate.set()
    until(lambda: "(no runs)" in r.text)


def test_presses_reach_the_controller_and_the_third_leaves(tmp_path):
    shell = ShellSession(make_session(tmp_path))
    box = RemoteBox(shell)
    presses = []
    box.on_interrupt = lambda: presses.append(1) or len(presses)
    for _ in range(3):
        box.post(Key("press"))
    with pytest.raises(LeaveNow):
        box.read()


def test_a_warning_of_the_box_goes_through_the_loop(rig):
    r = rig()
    r.say(Say("the editor could not start"), Stray("a library said this"))
    until(lambda: "the editor could not start" in r.text and "a library said this" in r.text)
    assert not r.console.log.blocks[-1].recorded  # nobody knows what it is: not for the transcript


def test_the_view_says_how_many_lines_were_read(rig):
    r = rig()
    r.say("/version", "/repo")
    until(lambda: r.box.view.taken == 2)


def test_ctrl_c_ends_the_child_a_command_waits_for(rig, monkeypatch, tmp_path):
    ended = []

    def handler(shell, cmd, console, confirm):
        ended.append(process.run_process([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path).returncode)
        return True

    monkeypatch.setitem(dispatch.COMMAND_HANDLERS, "doctor", handler)
    r = rig()
    r.say("/doctor")
    until(process.live_count)
    start = time.monotonic()
    r.thread.end_command()
    assert time.monotonic() - start < 0.2  # it does not hold up the screen
    until(lambda: "interrupted" in r.text)
    assert ended and ended[0] not in (0, None)


def test_abandon_cancels_the_job_even_when_the_loop_is_stuck(rig, monkeypatch):
    r = rig()
    until(lambda: r.box.view.prompt)
    seen = threading.Event()
    r.job(lambda ctx: ctx.cancel.wait(20) and seen.set())
    until(lambda: r.box.view.box.job_active)
    gate = threading.Event()
    monkeypatch.setattr(r.loop.controller, "pump", lambda: gate.wait(10) and 0)
    time.sleep(0.2)
    c = r.loop.controller
    c.abandon()
    assert c.wait(5) and seen.is_set() and c.presses == 0  # nothing of the controller's own was changed
    monkeypatch.undo()
    gate.set()
