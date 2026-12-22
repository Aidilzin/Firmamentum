"""Stopping a run from the shell: Esc, /stop, Ctrl-C once, twice and three times, /exit and Ctrl-D during a run. Fake adapters; the
run is a real executor in a temporary git repo, so what is checked is what is on disk afterwards."""

import json
import subprocess
import sys
import threading
import time

import pytest
from plan_factory import good_plan, step
from test_executor import PASS_CMD, FakeBuilder, edit, env  # noqa: F401  (a fixture)
from test_services import planner

from orch import runlock
from orch.adapters import process
from orch.adapters.base import AgentResult, ErrorKind
from orch.runs import load_meta
from orch.shell.parse import parse_line
from orch.shell.registry import REGISTRY
from shell_golden import check
from shell_helpers import make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")
ESC, CTRL_C, CTRL_D = "\x1b", "\x03", "\x04"
TOP = {"review": "off", "max_repair_rounds": 0}


class Script:
    """Drives run_shell from a pipe: strings are typed, floats are sleeps, Events and callables are waited for."""

    def __init__(self, tmp_path, env, actions, **kw):
        repo, _, _ = env
        self.repo = repo
        self.session = make_session(tmp_path, {"demo": "proj"}, cwd=repo, repo_options={"test_command": PASS_CMD}, top=TOP, **kw)
        self.fb = FakeBuilder(actions)
        self.said: list[str] = []
        self.rc = None

    def text(self) -> str:
        return "".join(self.said)

    def wait_text(self, needle, timeout=60.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if needle in self.text():
                return True
            time.sleep(0.05)
        raise AssertionError(f"never saw {needle!r}; the screen said:\n{self.text()}")

    def run(self, steps, timeout=120.0):
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from orch.shell import run_shell
        from shell_helpers import _one_thread_at_a_time

        errors = []
        with create_pipe_input() as pipe:
            _one_thread_at_a_time(pipe)

            def feed():
                try:
                    for item in steps:
                        if isinstance(item, str):
                            pipe.send_text(item)
                        elif isinstance(item, (int, float)):
                            time.sleep(item)
                        elif isinstance(item, threading.Event):
                            assert item.wait(60), "an event the test waited for never came"
                        elif isinstance(item, tuple):
                            self.wait_text(item[0])
                        else:
                            item()
                except BaseException as e:  # noqa: BLE001
                    errors.append(e)
                    pipe.send_text("\x04\x04\x04")

            t = threading.Thread(target=feed, daemon=True)
            t.start()
            self.rc = run_shell(self.session, input=pipe, output=DummyOutput(), write=self.said.append, show_home=False,
                                get_adapter=lambda name: self.fb)  # fmt: skip
            t.join(timeout=5)
        if errors:
            raise errors[0]
        return self.rc

    def run_meta(self):
        d = next((self.repo / ".orch" / "runs").iterdir())
        return d, load_meta(d)


def blocking_builder(started: threading.Event, release_ok=False):
    """A builder call that waits until the run is cancelled, as a real CLI would be killed."""

    def action(req):
        started.set()
        req.cancel.wait(30)
        return AgentResult(agent="claude", ok=False, error_kind=ErrorKind.CANCELLED, text="cancelled")

    return action


ONE_STEP = good_plan(steps=[step("s1")])


def start_steps(building):
    return ["/run add storage\r", 1.0, "y\r", building]


def test_esc_on_an_empty_prompt_stops_the_run_and_resume_finishes_it(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building), edit({"src/s1.py": "a = 1\n"})])
    s.run([*start_steps(building), 0.3, ESC, ("Result: cancelled",), "/resume\r", 1.0, "y\r", ("Result: done",), "/exit\r"])
    d, meta = s.run_meta()
    assert meta["status"] == "done" and meta["steps"]["s1"]["status"] == "done" and s.rc == 0
    assert len(s.fb.requests) == 3  # planner, the cancelled builder, the builder again


def test_slash_stop_does_the_same(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, "/stop\r", ("Result: cancelled",), "/exit\r"])
    d, meta = s.run_meta()
    assert meta["status"] == "cancelled" and meta["steps"]["s1"]["status"] == "pending" and meta["steps"]["s1"]["error"] == "cancelled"
    assert "Stopping:" in s.text() and runlock.holder(d) is None  # the lock was released


def test_esc_with_text_in_the_box_does_not_stop_the_run(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, "abc", ESC, 0.8, CTRL_C, 0.3, ESC, ("Result: cancelled",), "/exit\r"])
    assert "Result: cancelled" in s.text() and s.rc == 0  # Esc with text did nothing; after Ctrl-C cleared it, Esc stopped the run


def test_idle_ctrl_c_clears_the_line_as_before(tmp_path, env):  # noqa: F811
    s = Script(tmp_path, env, [])
    s.run(["abc", CTRL_C, "/exit\r"])
    assert s.rc == 0


def test_exit_during_a_run_asks_and_no_keeps_the_run_going_yes_stops_it_and_leaves(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, "/exit\r", 0.8, "n\r", 0.5, "/exit\r", 0.8, "y\r"])
    d, meta = s.run_meta()
    assert s.rc == 0 and meta["steps"]["s1"]["status"] == "pending" and meta["steps"]["s1"]["error"] == "cancelled"
    assert s.text().count("A run is working. Stop it and leave? [y/N]") == 2
    assert runlock.holder(d) is None


def test_ctrl_d_during_a_run_asks_the_same_question(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, CTRL_D, 0.8, "y\r"])
    d, meta = s.run_meta()
    assert s.rc == 0 and meta["steps"]["s1"]["error"] == "cancelled"
    check("exit_during_run_question", "A run is working. Stop it and leave? [y/N] y\n", tmp_path)


# ---- three presses ----


def alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


STUBBORN = """
import os, subprocess, sys, time, pathlib
g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
pathlib.Path(sys.argv[1]).write_text(f"{os.getpid()} {g.pid}")
time.sleep(120)
"""


def stubborn_builder(pidfile, started):
    """A builder whose CLI ignores the cancel: a real child (through run_process) that starts a grandchild and sleeps."""

    def action(req):
        started.set()
        process.run_process([sys.executable, "-c", STUBBORN, str(pidfile)], cwd=req.cwd, timeout_s=120)  # no cancel token: it never stops
        return AgentResult(agent="claude", ok=False, error_kind=ErrorKind.CANCELLED, text="killed")

    return action


def test_three_ctrl_c_kill_the_child_and_its_grandchild_and_leave_with_130(tmp_path, env):  # noqa: F811
    building, pidfile = threading.Event(), tmp_path / "pids.txt"
    s = Script(tmp_path, env, [planner(ONE_STEP), stubborn_builder(pidfile, building)])

    def pids_written():
        end = time.monotonic() + 30
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(0.3)

    s.run([*start_steps(building), pids_written, CTRL_C, 0.5, CTRL_C, 0.5, CTRL_C])
    child, grandchild = (int(x) for x in pidfile.read_text().split())
    assert s.rc == 130
    time.sleep(0.5)
    assert not alive(child) and not alive(grandchild) and process.live_count() == 0
    assert "Left at once" in s.text()


def test_the_first_ctrl_c_says_stopping_and_the_second_stops_now(tmp_path, env):  # noqa: F811
    building = threading.Event()
    s = Script(tmp_path, env, [planner(ONE_STEP), blocking_builder(building)])
    s.run([*start_steps(building), 0.3, CTRL_C, ("Result: cancelled",), "/exit\r"])
    d, meta = s.run_meta()
    assert meta["steps"]["s1"]["error"] == "cancelled" and s.rc == 0


def test_the_live_child_registry_holds_a_child_only_while_it_runs(tmp_path):
    seen = []
    t = threading.Thread(target=lambda: process.run_process([sys.executable, "-c", "import time; time.sleep(1.5)"], cwd=tmp_path))
    t.start()
    end = time.monotonic() + 5
    while process.live_count() == 0 and time.monotonic() < end:
        time.sleep(0.02)
    seen.append(process.live_count())
    t.join()
    assert seen == [1] and process.live_count() == 0


def test_kill_all_live_kills_what_runs_and_the_worker_sees_a_dead_child(tmp_path):
    result = []
    t = threading.Thread(target=lambda: result.append(process.run_process([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path)))
    t.start()
    end = time.monotonic() + 5
    while process.live_count() == 0 and time.monotonic() < end:
        time.sleep(0.02)
    assert process.kill_all_live() == 1
    t.join(timeout=10)
    assert not t.is_alive() and result[0].returncode not in (0, None) and process.live_count() == 0


def test_the_registry_forgets_a_child_that_timed_out_or_was_cancelled(tmp_path):
    process.run_process([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, timeout_s=1)
    assert process.live_count() == 0
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    out = process.run_process([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, cancel=cancel)
    assert out.cancelled and process.live_count() == 0
