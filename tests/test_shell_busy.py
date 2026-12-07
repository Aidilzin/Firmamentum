"""Typing while a run works: some lines run at once, some are refused, the rest are queued and run (with their own question) after the
run ends; stopping the run keeps the queue; Up takes the newest queued line back. Fake adapters and a real executor."""

import threading

import pytest
from plan_factory import good_plan, step
from test_executor import edit, env  # noqa: F401  (a fixture)
from test_services import planner
from test_shell_stop import ESC, ONE_STEP, Script, blocking_builder, start_steps

from orch.adapters.base import AgentResult, ErrorKind
from orch.shell import dispatch as dispatch_mod
from orch.shell.controller import Job, RunController
from orch.shell.dispatch import NOW, REFUSE, during_run, refusal
from orch.shell.parse import Command, parse_line
from orch.shell.registry import COMMANDS, REGISTRY
from shell_golden import check
from shell_helpers import make_session, no_real_cli, type_into_box  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")

QUEUED = {"run", "plan", "ask", "sandbox", "runs", "show", "diff", "doctor", "version", "model", "ascii", "clear", "forget"}


def waiting_builder(started: threading.Event, release: threading.Event):
    """A builder that waits for the test to let it finish (it does not look at the cancel token), then edits a file."""
    done = edit({"src/s1.py": "a = 1\n"})

    def action(req):
        started.set()
        release.wait(60)
        return done(req)

    return action


def test_every_command_has_one_fate_while_a_run_works():
    names = {spec.name for spec in COMMANDS}
    assert NOW | REFUSE | QUEUED == names, names - (NOW | REFUSE | QUEUED)
    assert not (NOW & REFUSE) and not (NOW & QUEUED) and not (REFUSE & QUEUED)
    for name in sorted(names):
        how = during_run(Command(REGISTRY[name]))
        assert how == ("now" if name in NOW else "refuse" if name in REFUSE else "queue"), name
    assert during_run(parse_line("fix the bug", REGISTRY)) == "queue" and during_run(parse_line("", REGISTRY)) == "now"


def test_the_refusal_names_the_command_and_what_to_do(tmp_path):
    text = refusal("approve")
    assert text.startswith("/approve waits for nothing") and "/stop first" in text
    check("refused_during_run", text + "\n", tmp_path)


def test_lines_typed_during_a_run_run_now_are_refused_or_queued(tmp_path, env, monkeypatch):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    from orch.shell import quick

    monkeypatch.setattr(quick, "load_meta", lambda d: (_ for _ in ()).throw(AssertionError("/status read meta.json of the running run")))
    s.run([*start_steps(building), 0.3, "/status\r", ("Run: ",), "/approve\r", ("waits for nothing",), "/diff\r", ("queued 1: /diff",), ESC,
           ("not run (you stopped the run)",), "/exit\r"])  # fmt: skip
    text = s.text()
    assert "status:" in text and "executing" in text  # /status answered from the last event, while running
    assert "/approve waits for nothing" in text and "queued 1: /diff" in text
    assert "1 queued line not run (you stopped the run)" in text
    check("queued_line", "\n".join(line for line in text.splitlines() if "queued 1:" in line) + "\n", tmp_path)
    check("queue_not_run", "\n".join(line for line in text.splitlines() if "not run (you stopped" in line) + "\n", tmp_path)


def test_queued_lines_run_in_order_after_the_run_and_free_text_still_asks(tmp_path, env):  # noqa: F811
    building, release = threading.Event(), threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), waiting_builder(building, release)])
    s.run([*start_steps(building), 0.3, "/version\r", ("queued 1:",), "/runs\r", ("queued 2:",), "please fix it\r", ("queued 3:",), release.set,
           ("Result: done",), 1.5, "n\r", ("Nothing was spent",), "/exit\r"])  # fmt: skip
    text = s.text()
    done = text.index("Result: done")
    version = text.index("claude:")  # /version prints the claude version line
    runs = text.index("20", version)  # /runs prints the run id (a timestamp) after it
    asked = text.index("Run this task? [r]un  [p]lan  [N]o n")
    assert done < version < runs < asked  # the run's result, then the queued lines in the order typed, the free text last
    assert len(s.fb.requests) == 2  # nothing was spent by the queued task: planner + builder only


def test_up_takes_the_newest_queued_line_back_into_the_box(tmp_path):
    session = make_session(tmp_path)

    def setup(box, shell):
        c = RunController(None, shell)
        c.queue[:] = ["/diff", "/runs"]
        box.pull_back, box.queue_waits = c.pop_last, lambda: bool(c.queue)

    result, _, _ = type_into_box(session, "", final="\x1b[A\r", setup=setup)
    assert result == "/runs"  # the newest; "/diff" is still queued


def test_up_with_text_in_the_box_is_the_history_as_before(tmp_path):
    session = make_session(tmp_path)

    def setup(box, shell):
        c = RunController(None, shell)
        c.queue[:] = ["/runs"]
        box.pull_back, box.queue_waits = c.pop_last, lambda: bool(c.queue)
        box.history.append_string("/version")

    result, _, _ = type_into_box(session, "", final="x\x1b[A\r", setup=setup)
    assert result != "/runs"


def test_a_stopped_run_keeps_its_queue_and_up_brings_a_line_back(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, "/runs\r", ("queued 1: /runs",), ESC, ("not run (you stopped the run)",), 0.5, "\x1b[A", 0.5, "\r", ("cancelled   ",), "/exit\r"])
    text = s.text()
    assert "queued 1: /runs" in text
    held = text.index("not run (you stopped the run)")
    assert text.find("cancelled   ", held) > held  # /runs ran only after Up brought it back
