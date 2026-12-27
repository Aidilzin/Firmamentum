"""run_process with python -c stand-ins, never a real agent."""

import os
import subprocess
import sys
import threading
import time

import pytest

from orch.adapters import process, winjob
from orch.adapters.process import run_process
from orch.sandbox import process_alive


def _utf8_env():
    return {**os.environ, "PYTHONIOENCODING": "utf-8"}


def test_captures_stdout_and_exit_code(tmp_path):
    o = run_process([sys.executable, "-c", "print('hi')"], cwd=tmp_path, timeout_s=30)
    assert o.stdout.strip() == "hi" and o.returncode == 0 and not o.timed_out


def test_non_ascii_stdout(tmp_path):
    o = run_process([sys.executable, "-c", "print('café ✓')"], cwd=tmp_path, env=_utf8_env(), timeout_s=30)
    assert o.stdout.strip() == "café ✓"


def test_non_ascii_stdin_roundtrip(tmp_path):
    code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    o = run_process([sys.executable, "-c", code], cwd=tmp_path, stdin_text="café ✓ 日本語", timeout_s=30)
    assert o.stdout == "café ✓ 日本語"


def test_stdin_newlines_are_not_translated(tmp_path):
    code = "import sys; print(repr(sys.stdin.buffer.read()))"
    o = run_process([sys.executable, "-c", code], cwd=tmp_path, stdin_text="a\nb\n\nc", timeout_s=30)
    assert "\\r" not in o.stdout  # repr() would show an escaped \r
    assert "a\\nb\\n\\nc" in o.stdout


def test_invalid_utf8_is_replaced_not_raised(tmp_path):
    code = "import sys; sys.stdout.buffer.write(bytes([111, 107, 32, 255, 254]))"
    o = run_process([sys.executable, "-c", code], cwd=tmp_path, timeout_s=30)
    assert o.stdout.startswith("ok ")


def test_timeout_kills_process(tmp_path):
    t0 = time.perf_counter()
    o = run_process([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path, timeout_s=1)
    assert o.timed_out
    assert time.perf_counter() - t0 < 20


def test_timeout_kills_grandchild(tmp_path):
    marker = tmp_path / "alive.txt"
    child = (
        "import time, pathlib\n"
        "for _ in range(150):\n"
        f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
        "    time.sleep(0.2)\n"
    )
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)"
    o = run_process([sys.executable, "-c", parent], cwd=tmp_path, timeout_s=3)
    assert o.timed_out
    time.sleep(0.5)
    marker.unlink(missing_ok=True)
    time.sleep(1.0)
    assert not marker.exists()  # the grandchild is no longer writing


def test_not_found(tmp_path):
    o = run_process(["definitely-not-a-real-exe-xyz"], cwd=tmp_path, timeout_s=5)
    assert o.not_found


def test_interrupt_kills_the_child(tmp_path, monkeypatch):
    marker = tmp_path / "alive.txt"
    child = (
        "import time, pathlib\n"
        "for _ in range(150):\n"
        f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
        "    time.sleep(0.2)\n"
    )
    real = subprocess.Popen.communicate

    def boom(self, *a, **k):
        time.sleep(1.0)  # let the child start writing
        monkeypatch.setattr(subprocess.Popen, "communicate", real)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", boom)
    with pytest.raises(KeyboardInterrupt):
        run_process([sys.executable, "-c", child], cwd=tmp_path, timeout_s=60)
    time.sleep(0.5)
    marker.unlink(missing_ok=True)
    time.sleep(1.0)
    assert not marker.exists()


# ---------- a plain child has its own hidden console, nothing to read, and a job ----------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="consoles and jobs are a Windows thing")

CONSOLE_PIDS = """
import ctypes
pids = (ctypes.c_uint32 * 64)()
n = ctypes.windll.kernel32.GetConsoleProcessList(pids, 64)
print(*pids[:n])
"""


@windows_only
def test_a_plain_child_has_a_console_of_its_own(tmp_path):
    o = run_process([sys.executable, "-c", CONSOLE_PIDS], cwd=tmp_path, timeout_s=30)
    pids = {int(x) for x in o.stdout.split()}
    assert pids and os.getpid() not in pids  # it has a console, and orch is not in it


@windows_only
def test_a_plain_child_is_started_hidden_and_with_no_input(tmp_path, monkeypatch):
    seen = []
    real = subprocess.Popen

    def recording(*args, **kw):
        seen.append(kw)
        return real(*args, **kw)

    monkeypatch.setattr(subprocess, "Popen", recording)
    o = run_process([sys.executable, "-c", "print('ran')"], cwd=tmp_path, timeout_s=30)
    assert o.stdout.strip() == "ran"
    (kw,) = seen
    assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW and kw["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert kw["stdin"] == subprocess.DEVNULL


def test_a_child_that_asks_for_input_fails_fast(tmp_path):
    t0 = time.perf_counter()
    o = run_process([sys.executable, "-c", "input('Password: ')"], cwd=tmp_path, timeout_s=60)
    assert o.returncode == 1 and "EOFError" in o.stderr and not o.timed_out
    assert time.perf_counter() - t0 < 30


ORPHANED = """
import pathlib, subprocess, sys, time
middle = ("import pathlib, subprocess, sys; g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
          "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); pathlib.Path(sys.argv[1]).write_text(str(g.pid))")
subprocess.run([sys.executable, "-c", middle, sys.argv[1]])
print("ready", flush=True)
time.sleep(float(sys.argv[2]))
"""


def _gone(pid: int) -> bool:
    end = time.monotonic() + 5
    while process_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not process_alive(pid)


@windows_only
def test_cancel_reaches_a_grandchild_whose_parent_has_exited(tmp_path):
    pidfile, cancel, done = tmp_path / "pid", threading.Event(), []
    worker = threading.Thread(target=lambda: done.append(
        run_process([sys.executable, "-c", ORPHANED, str(pidfile), "120"], cwd=tmp_path, timeout_s=120, cancel=cancel)))  # fmt: skip
    worker.start()
    end = time.monotonic() + 30
    while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < end:
        time.sleep(0.05)
    pid = int(pidfile.read_text())
    assert process_alive(pid)
    cancel.set()
    worker.join(30)
    assert done[0].cancelled and _gone(pid)


@windows_only
def test_what_a_plain_child_leaves_running_ends_with_the_call(tmp_path):
    pidfile = tmp_path / "pid"
    o = run_process([sys.executable, "-c", ORPHANED, str(pidfile), "0"], cwd=tmp_path, timeout_s=60)
    assert o.returncode == 0 and o.stdout.strip() == "ready" and _gone(int(pidfile.read_text()))


@windows_only
def test_a_plain_child_that_cannot_be_contained_never_runs(tmp_path, monkeypatch):
    def refuse(*args):
        raise winjob.ContainmentError("nope")

    monkeypatch.setattr(winjob, "_assign", refuse)
    marker = tmp_path / "ran"
    o = run_process([sys.executable, "-c", f"open({str(marker)!r}, 'w')"], cwd=tmp_path, timeout_s=30)
    assert "so it was not run: nope" in o.error and o.returncode is None and not marker.exists()


@windows_only
@pytest.mark.parametrize("on_line", [None, lambda line: None], ids=["plain", "streaming"])
def test_a_child_killed_before_it_was_resumed_is_a_dead_child_not_a_failed_start(tmp_path, monkeypatch, on_line):
    real = winjob._resume

    def killed_first(pid):  # the third Ctrl-C lands after the child is registered and before it runs
        assert process.kill_all_live() == 1
        real(pid)

    monkeypatch.setattr(winjob, "_resume", killed_first)
    marker = tmp_path / "ran"
    o = run_process([sys.executable, "-c", f"open({str(marker)!r}, 'w')"], cwd=tmp_path, timeout_s=30, on_line=on_line)
    assert o.error == "" and o.returncode not in (0, None) and not marker.exists() and process.live_count() == 0


@windows_only
def test_a_paused_child_that_does_not_end_is_killed_and_never_returned(tmp_path, monkeypatch):
    made = []

    def held(proc, job):
        made.append(proc)
        job.terminated = True  # ended by someone, as far as the job knows, but the child is still there, paused

    def refuse(pid):
        raise winjob.ContainmentError("nope")

    monkeypatch.setattr(winjob, "_resume", refuse)
    monkeypatch.setattr(winjob, "KILLED_WAIT_S", 0.3)
    marker = tmp_path / "ran"
    with pytest.raises(winjob.ContainmentError, match="did not end; it was killed"):
        winjob.spawn([sys.executable, "-c", f"open({str(marker)!r}, 'w')"], on_contained=held, cwd=tmp_path)
    assert made[0].poll() is not None and _gone(made[0].pid) and not marker.exists()
