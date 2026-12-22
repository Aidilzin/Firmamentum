"""The run controller (no terminal): one worker per job, events pumped and printed on the main thread."""

import threading
from types import SimpleNamespace

import pytest

from orch import events as ev
from orch.shell.console import ShellConsole
from orch.shell.controller import BusyError, Job, RunController
from orch.shell.runlines import event_lines, progress_for, result_text
from orch.theme import Theme
from shell_golden import check

THEME = Theme("dark", color=False, ascii_=True)
META = {"steps": {"s1": {"status": "running"}, "s2": {"status": "pending"}}}


def make(write=None, buf_size=500):
    out: list[str] = []
    console = ShellConsole(lambda: THEME, write=write or out.append, width=80)
    shell = SimpleNamespace(invalidate=lambda: None, run_id=None, activity=None)
    return RunController(console, shell, buf_size=buf_size), shell, out


def finish(c, timeout=5.0):
    assert c.wait(timeout)
    return c.pump()


def test_events_print_in_order_and_the_result_comes_last():
    c, shell, out = make()
    seen = []

    def work(ctx):
        ctx.on_event(ev.StepStarted(1, "r", META, "s1", "Add storage", "build"))
        ctx.log("[s1] reviewing")
        ctx.on_event(ev.StepFinished(2, "r", META, "s1", "abcdef1234"))
        ctx.on_event(ev.RunFinished(3, "r", META, "done"))
        return "RESULT"

    c.start(Job("run", work, done=lambda r: (seen.append(r), c.console.line("Result: " + r))))
    assert shell.activity is not None and c.active
    finish(c)
    text = "".join(out)
    assert text.index("s1: Add storage") < text.index("Loschmidt") < text.index("s1: done, committed abcdef12") < text.index("Result: RESULT")
    assert seen == ["RESULT"] and not c.active and shell.activity is None


def test_a_second_job_is_refused_while_one_works():
    c, _, _ = make()
    gate = threading.Event()
    c.start(Job("run", lambda ctx: gate.wait(5)))
    with pytest.raises(BusyError, match="/stop"):
        c.start(Job("plan", lambda ctx: None))
    gate.set()
    finish(c)
    c.start(Job("plan", lambda ctx: None))  # idle again
    finish(c)


def test_the_run_id_is_set_when_a_job_starts():
    c, shell, _ = make()
    c.start(Job("exec", lambda ctx: None, run_id="20261207T1-add"))
    assert shell.run_id == "20261207T1-add"
    finish(c)


def test_a_worker_exception_becomes_an_error_line_and_the_controller_goes_idle():
    c, shell, out = make()

    def boom(ctx):
        raise ValueError("kaput")

    c.start(Job("run", boom, done=lambda r: out.append("DONE-SHOULD-NOT-RUN")))
    finish(c)
    text = "".join(out)
    assert "internal error" in text and "kaput" in text and "DONE-SHOULD-NOT-RUN" not in text
    assert not c.active and shell.activity is None and isinstance(c.last_error, ValueError)


def test_a_full_buffer_that_is_never_pumped_still_delivers_the_terminal_event():
    c, _, out = make(buf_size=5)

    def work(ctx):
        for i in range(200):
            ctx.log(f"note {i}")
        ctx.on_event(ev.Stopped(1, "r", META, "awaiting_approval", "s1", "needs approval"))

    got = []
    original = c._apply
    c._apply = lambda e: (got.append(e), original(e))[1]
    c.start(Job("run", work))
    assert c.wait(5)  # the worker never blocked on the full buffer
    c.pump()
    assert isinstance(got[-1], ev.Stopped) and sum(isinstance(e, ev.Stopped) for e in got) == 1 and len(got) <= 5


def test_nothing_is_written_from_the_worker_thread():
    writers = set()
    main = threading.current_thread()

    def write(text):
        writers.add(threading.current_thread())

    c, _, _ = make(write=write)

    def work(ctx):
        for i in range(20):
            ctx.log(f"line {i}")
            ctx.on_event(ev.StepFinished(i, "r", META, "s1", None))

    c.start(Job("run", work, done=lambda r: c.console.line("done")))
    while c.active:
        c.pump()
        c.wait(0.01)
    assert writers == {main}


def test_cancel_sets_the_token_and_the_executor_stops_and_press_counts():
    c, _, _ = make()
    calls = []
    exe = SimpleNamespace(cancel=lambda: calls.append("cancel"), stop_now=lambda: calls.append("stop_now"))
    stop = threading.Event()

    def work(ctx):
        ctx.attach(exe)
        ctx.cancel.wait(5)
        stop.set()

    c.start(Job("run", work))
    while c._ctx.executor is None:
        pass
    assert c.press() == 1 and c.press() == 2 and c.press() == 3
    assert calls == ["cancel", "cancel", "stop_now", "cancel", "stop_now"] and c.stopped_by_you  # press 1; press 2; press 3
    finish(c)
    assert c.presses == 0 and not c.press()  # idle: nothing to press


def test_progress_follows_the_step_and_the_phase():
    started = ev.StepStarted(1, "r", META, "s2", "Second", "build")
    p = progress_for(started, None)
    assert (p.role, p.word, p.step, p.index, p.of) == ("builder", "building", "s2", 2, 2)
    p = progress_for(ev.PhaseChanged(2, "r", META, "s2", "review"), p)
    assert (p.role, p.word) == ("reviewer", "reviewing") and p.index == 2
    assert progress_for(ev.StepFinished(3, "r", META, "s2", None), p) == p


def test_result_text():
    assert result_text("done", None, "") == "done"
    assert result_text("awaiting_approval", "s2", "needs approval") == "awaiting_approval (s2): needs approval"


def test_golden_event_lines(tmp_path):
    seen: set[str] = set()
    events = [ev.StepStarted(1, "r", META, "s1", "Add storage", "build"), ev.Note(0, "", {}, "[s1] ok: running builder"),
              ev.AgentFinished(2, "r", META, "s1", "builder", 10, False, "timeout"), ev.StepFinished(3, "r", META, "s1", "abc1234567"),
              ev.StepStarted(4, "r", META, "s2", "Second", "need_repair")]  # fmt: skip
    lines = [f"{ln.attr or '-':8} {ln.text}" for e in events for ln in event_lines(e, seen)]
    check("run_events_lines", "\n".join(lines) + "\n", tmp_path)

