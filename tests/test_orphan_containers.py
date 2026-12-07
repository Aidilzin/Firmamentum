"""Sandbox containers nobody will clean up: labelled with the orch process, found by pid or by run, removed at launch, by doctor and
on the third Ctrl-C. The engine is tests/docker_sim.py."""

import os
import threading

import pytest
from plan_factory import good_plan, step
from test_executor import env  # noqa: F401  (a fixture)
from test_services import planner
from test_shell_stop import CTRL_C, ONE_STEP, Script, start_steps, stubborn_builder

from orch import sandbox
from orch.shell import loop
from orch.shell import run_shell
from shell_helpers import make_session, no_real_cli  # noqa: F401

DEAD = 2_000_000_000  # no process has this pid


def box(cid, run, pid="", status="Up 1 minute"):
    return sandbox.Container(cid, run, status, str(pid))


def test_every_container_carries_the_run_and_the_pid_of_the_orch_that_started_it():
    argv = sandbox._hardening(sandbox.Spec(image="orch-sbx:py312", memory="4g", cpus=4), "run-1", "orch-run-1-ab")
    labels = [argv[i + 1] for i, a in enumerate(argv) if a == "--label"]
    assert labels == ["orch.run=run-1", f"orch.pid={os.getpid()}"]


def test_find_orphans_by_pid_and_by_run():
    runs = {"live": ("executing", True), "dead": ("executing", False), "done": ("done", False)}
    cs = [box("aaaaaaaaaaaa", "live", 11), box("bbbbbbbbbbbb", "live", 12), box("cccccccccccc", "dead", 11), box("dddddddddddd", "done"),
          box("eeeeeeeeeeee", "nobody", 11), box("ffffffff0000", "manual-x1", 11), box("ffffffff0001", "manual-x2", 12), box("ffffffff0002", "manual-x3")]  # fmt: skip
    found = {o.container.id: o.why for o in sandbox.find_orphans(cs, runs, lambda p: p == 11)}
    assert set(found) == {"bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd", "eeeeeeeeeeee", "ffffffff0001"}
    assert "pid 12) is gone" in found["bbbbbbbbbbbb"] and "died mid-step" in found["cccccccccccc"]
    assert found["dddddddddddd"] == "the run is done" and "no run with this id" in found["eeeeeeeeeeee"]


def test_process_alive_knows_itself_and_a_pid_that_does_not_exist():
    assert sandbox.process_alive(os.getpid()) and not sandbox.process_alive(DEAD) and not sandbox.process_alive(0)


def test_sweep_mine_removes_only_this_process_containers_and_only_if_it_started_one(fake_docker, monkeypatch):
    monkeypatch.setattr(sandbox, "started_here", False)
    mine, other = fake_docker.plant("r1", pid=os.getpid()), fake_docker.plant("r1", pid=DEAD)
    assert sandbox.sweep_mine() == [] and fake_docker.calls == []  # never started one: the engine is not even asked
    monkeypatch.setattr(sandbox, "started_here", True)
    assert sandbox.sweep_mine() == [mine.id]
    assert list(fake_docker.boxes) == [other.name]


# ---- launch ----


def test_launch_removes_orphans_and_prints_one_line_each(tmp_path, fake_docker):
    session = make_session(tmp_path)
    fake_docker.plant("20200101T000000Z-gone", pid=DEAD)
    fake_docker.plant("manual-keepme", pid=os.getpid())
    lines = loop.reap_orphans(session)
    assert len(lines) == 1 and lines[0].startswith("removed sandbox container ") and "is gone" in lines[0]
    assert len(fake_docker.boxes) == 1
    assert loop.reap_orphans(session) == []  # nothing left to say


def test_launch_without_a_docker_repo_never_asks_the_engine(tmp_path, fake_docker):
    session = make_session(tmp_path, repo_options={"sandbox": "off"})
    fake_docker.plant("20200101T000000Z-gone", pid=DEAD)
    assert loop.reap_orphans(session) == [] and fake_docker.calls == []


def test_the_shell_shows_what_launch_removed_before_the_first_prompt(tmp_path):
    said: list[str] = []
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe:
        pipe.send_text("/exit\r")
        run_shell(make_session(tmp_path), input=pipe, output=DummyOutput(), write=said.append, show_home=False,
                  reap=lambda: ["removed sandbox container abc123abc123 (run r; test)"])  # fmt: skip
    assert "removed sandbox container abc123abc123" in "".join(said)


# ---- the third Ctrl-C ----


@pytest.mark.slow
def test_the_third_ctrl_c_removes_the_containers_this_shell_started(tmp_path, env, fake_docker, monkeypatch):  # noqa: F811
    building, pidfile = threading.Event(), tmp_path / "pids.txt"
    s = Script(tmp_path, env, [planner(ONE_STEP), stubborn_builder(pidfile, building)])
    mine = fake_docker.plant("some-run", pid=os.getpid())  # a container the killed docker CLI left running
    other = fake_docker.plant("some-run", pid=DEAD)  # not ours: left for the launch sweep
    monkeypatch.setattr(sandbox, "started_here", True)

    def pids_written():
        import time

        end = time.monotonic() + 30
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(0.3)

    s.run([*start_steps(building), pids_written, CTRL_C, 0.5, CTRL_C, 0.5, CTRL_C])
    assert s.rc == 130 and list(fake_docker.boxes) == [other.name]
    assert "1 sandbox container removed" in s.text()
