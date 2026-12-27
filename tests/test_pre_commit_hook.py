"""Tests for .githooks/pre_commit_tests.py."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK_SCRIPT = Path(__file__).resolve().parents[1] / ".githooks" / "pre_commit_tests.py"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job object containment is win32-only")
def test_contain_puts_child_process_in_job_without_error(tmp_path):
    """On Windows, contain() creates a job object, assigns a child process to it (IsProcessInJob), and logs no error."""
    log_path = tmp_path / "hook.log"
    probe = f"""
import ctypes, importlib.util, subprocess, sys
from ctypes import wintypes

spec = importlib.util.spec_from_file_location("pre_commit_tests", {str(HOOK_SCRIPT)!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.LOG_PATH = {str(log_path)!r}

mod.contain()
assert len(mod._KEEP) == 1, f"expected job handle in _KEEP, got {{mod._KEEP!r}}"
job = mod._KEEP[0]

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
try:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k.IsProcessInJob.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    hproc = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, child.pid)
    assert hproc, f"OpenProcess failed: {{ctypes.get_last_error()}}"
    try:
        in_job = wintypes.BOOL(False)
        ok = k.IsProcessInJob(hproc, job, ctypes.byref(in_job))
        assert ok, f"IsProcessInJob failed: {{ctypes.get_last_error()}}"
        assert bool(in_job.value), "child process is not in the job object created by contain()"
    finally:
        k.CloseHandle(hproc)
finally:
    child.terminate()
    child.wait(timeout=5)
"""
    res = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"stdout={res.stdout!r}\nstderr={res.stderr!r}"
    log_text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    assert "contain failed" not in log_text
    assert "job object not set up" not in log_text


COLOUR_VARS = ("NO_COLOR", "FORCE_COLOR", "PY_COLORS", "GITHUB_ACTIONS", "TTY_COMPATIBLE", "TTY_INTERACTIVE")


@pytest.mark.parametrize("names", [COLOUR_VARS[:1], COLOUR_VARS[1:]], ids=["colour off", "colour forced"])
def test_the_colour_settings_of_the_outer_shell_do_not_reach_the_tests(names):
    """Tests that check colour, and tests that check plain text, pass whatever the shell that runs pytest has set."""
    tests = Path(__file__).parent
    env = {k: v for k, v in os.environ.items() if k not in COLOUR_VARS and not k.startswith("PYTEST_")}
    env.update(dict.fromkeys(names, "1"))
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"{tests / 'test_shell_console.py'}::test_demon_line_has_glyph_and_name_and_hangs_wrapped_text",
         f"{tests / 'test_phase6a.py'}::test_home_screen_via_cli_and_help_stays_standard"],
        cwd=tests.parent, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )  # fmt: skip
    assert res.returncode == 0, res.stdout[-3000:]


def test_the_hook_drops_the_outer_shell_s_settings_and_keeps_the_rest():
    spec = importlib.util.spec_from_file_location("pre_commit_tests", HOOK_SCRIPT)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    dropped = dict.fromkeys((*COLOUR_VARS, "COLUMNS", "LINES", "TERM", "GIT_DIR"), "1")
    assert hook.clean_env({**dropped, "PATH": "p"}) == {"PATH": "p"}
