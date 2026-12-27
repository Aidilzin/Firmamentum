"""The suite's guard (real_cli_guard.py): the real CLIs cannot be started, whatever way is tried; stand-ins can."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import real_cli_guard
from real_cli_guard import real_cli

from orch.adapters.process import run_process


@pytest.fixture
def attempts():
    """What the guard wrote down in this test, which tries on purpose."""
    yield real_cli_guard.attempts
    real_cli_guard.attempts.clear()


@pytest.mark.parametrize("name", ["claude", "agy"])
@pytest.mark.parametrize("on_line", [None, lambda line: None], ids=["plain", "streaming"])
def test_starting_a_real_cli_fails_and_names_the_test(tmp_path, attempts, name, on_line):
    with pytest.raises(AssertionError, match=f"test_starting_a_real_cli.* tried to start the real {name} "):
        run_process([name, "--version"], cwd=tmp_path, timeout_s=5, on_line=on_line)
    with pytest.raises(AssertionError):
        subprocess.run([name, "--version"])
    assert len(attempts) == 2


@pytest.mark.parametrize("args,found", [
    ("claude --version", True), (["cmd", "/c", "claude --version"], True), (["pwsh", "-c", "agy"], True), ([r"C:\bin\AGY.EXE"], True),
    (["git", "commit", "-m", "claude"], False), ([sys.executable, "claude.py"], False), (["C:/claude/python.exe"], False),
])  # fmt: skip
def test_what_counts_as_a_real_cli(args, found):
    assert (real_cli(args) is not None) is found


@pytest.mark.skipif(sys.platform != "win32", reason="a .cmd stand-in")
def test_a_stand_in_with_the_same_name_still_runs(tmp_path):
    (tmp_path / "claude.cmd").write_text("@echo stand-in\n", encoding="utf-8")
    assert run_process([str(tmp_path / "claude.cmd")], cwd=tmp_path, timeout_s=30).stdout.strip() == "stand-in"


def test_an_orch_in_a_process_of_its_own_writes_its_attempts_to_the_log(tmp_path):
    """What tty/launch.py does; `no_real_agent_cli` reads the log of a terminal test."""
    log = tmp_path / "attempts.log"
    code = "import real_cli_guard, subprocess\nreal_cli_guard.install()\ntry:\n    subprocess.run(['agy', '--version'])\nexcept AssertionError:\n    print('stopped')"
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, capture_output=True, text=True, env={**os.environ, real_cli_guard.LOG_ENV: str(log)})
    assert out.stdout.strip() == "stopped" and "tried to start the real agy" in log.read_text(encoding="utf-8")
