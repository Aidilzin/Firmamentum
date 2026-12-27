"""A test command that hangs, in a real terminal: it no longer shares orch's console, so Ctrl-C has to reach it through orch, in the
inline shell and in a one-shot command alike. The agents are fakes; the test command is a real child with a real grandchild."""

import sys
import time
from pathlib import Path

from git_helpers import git, make_repo
from test_tty_title import alive

CTRL_C = "\x03"

HANG = """
import ctypes, pathlib, subprocess, sys, time, os
ctypes.windll.kernel32.SetConsoleTitleW("HIJACKED by a test")
g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
out = pathlib.Path(sys.argv[1])
out.with_suffix(".tmp").write_text(f"{os.getpid()} {g.pid}")
os.replace(out.with_suffix(".tmp"), out)
time.sleep(120)
"""


def hanging_tests(tmp_path) -> tuple[dict, Path]:
    """The repo options of a repo whose test command writes two pids to a file and never ends, and that file."""
    make_repo(tmp_path / "proj")
    script, pids = tmp_path / "hang.py", tmp_path / "pids"
    script.write_text(HANG, encoding="utf-8")
    command = " ".join(f'"{Path(p).as_posix()}"' for p in (sys.executable, script, pids))
    return {"test_command": command, "sandbox": "off"}, pids


def running_pids(pids: Path) -> list[int]:
    deadline = time.monotonic() + 30
    while not pids.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    found = [int(x) for x in pids.read_text().split()]
    assert all(alive(p) for p in found)
    return found


def all_dead(found: list[int]) -> bool:
    deadline = time.monotonic() + 10
    while any(alive(p) for p in found) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not any(alive(p) for p in found)


def test_ctrl_c_stops_a_hanging_test_in_the_inline_shell(tty, tmp_path):
    options, pids = hanging_tests(tmp_path)
    s = tty(env={"ORCH_TTY_FAKE": "work"}, config_ui={"reduced_motion": True}, repo_options=options)
    s.wait_for_prompt()
    s.type("/run add a helper")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    found = running_pids(pids)
    assert "HIJACKED" not in s.raw and "demo" in s.title
    s.send(CTRL_C)
    s.wait_for("Result: cancelled")
    assert all_dead(found)
    s.settle()
    s.send("/exit\r")
    assert s.wait_exit() == 0


def test_ctrl_c_stops_a_hanging_test_in_a_one_shot_run(tty, tmp_path):
    options, pids = hanging_tests(tmp_path)
    s = tty(env={"ORCH_TTY_FAKE": "work"}, repo_options=options, args=["run", "add a helper", "--repo", "demo"])
    found = running_pids(pids)
    assert "HIJACKED" not in s.raw
    s.send(CTRL_C)
    assert s.wait_exit(30) == 130
    assert all_dead(found)


def slow_status(repo: Path, tmp_path: Path) -> Path:
    """Make every `git status` of the repo hang in a child of git's own (its file system monitor hook); returns the pid file."""
    pids, script = tmp_path / "gitpid", tmp_path / "monitor.py"
    script.write_text(f"import os, pathlib, time\np = pathlib.Path({str(pids)!r})\np.with_suffix('.t').write_text(str(os.getpid()))\n"
                      "os.replace(p.with_suffix('.t'), p)\ntime.sleep(60)\n", encoding="utf-8")  # fmt: skip
    hook = tmp_path / "monitor.sh"
    hook.write_text(f"#!/bin/sh\nexec '{Path(sys.executable).as_posix()}' '{script.as_posix()}'\n", encoding="utf-8", newline="\n")
    git(repo, "config", "core.fsmonitor", hook.as_posix())
    return pids


def test_ctrl_c_stops_a_hanging_git_in_the_inline_shell(tty, tmp_path):
    options, _ = hanging_tests(tmp_path)
    pids = slow_status(tmp_path / "proj", tmp_path)
    s = tty(env={"ORCH_TTY_FAKE": "work"}, config_ui={"reduced_motion": True}, repo_options=options)
    s.wait_for_prompt()
    s.type("/run add a helper")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    found = running_pids(pids)
    s.send(CTRL_C)
    s.wait_for("stopped by Ctrl-C")
    assert all_dead(found) and s.alive()
    s.wait_for("type / for commands")
    s.send("/exit\r")
    assert s.wait_exit() == 0


def test_ctrl_c_stops_a_hanging_git_in_a_one_shot_run(tty, tmp_path):
    options, _ = hanging_tests(tmp_path)
    pids = slow_status(tmp_path / "proj", tmp_path)
    s = tty(env={"ORCH_TTY_FAKE": "work"}, repo_options=options, args=["run", "add a helper", "--repo", "demo"])
    found = running_pids(pids)
    s.send(CTRL_C)
    assert s.wait_exit(30) == 130
    assert all_dead(found)
