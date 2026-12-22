"""The streaming side of run_process: reading lines as they come, stopping, orphans and the job that holds a child.

Python stand-ins only, never a real agent."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from orch import budget
from orch.adapters import AgentRequest, ErrorKind, process, winjob
from orch.adapters.base import AgentAdapter
from orch.adapters.common import parse_process_json
from orch.adapters.process import run_process
from orch.config import load_config
from orch.router import call_role
from orch.sandbox import process_alive

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows thing")

RESULT = json.dumps({"type": "result", "result": "done"})

# Writes its pid, then lives for a minute. With a second argument it also writes a line to stdout every 50 ms.
GRANDCHILD = """
import os, pathlib, sys, time
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
end = time.time() + 60
while time.time() < end:
    if len(sys.argv) > 2:
        sys.stdout.write("noise\\n")
        sys.stdout.flush()
    time.sleep(0.05)
"""


def py(code, *args):
    return [sys.executable, "-c", code, *map(str, args)]


def family(pids: Path, *, first: str = "", last: str = "", chatty: bool = False, holds_pipes: bool = True) -> list[str]:
    """A child that runs `first`, starts a grandchild (holding the child's stdout and stderr unless told not to), waits until
    it is up, then runs `last`. Their pids are written to `pids/child` and `pids/grand`."""
    wires = "stdout=sys.stdout, stderr=sys.stderr" if holds_pipes else (
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL")  # fmt: skip
    extra = ", 'chatty'" if chatty else ""
    code = f"""
import os, pathlib, subprocess, sys, time
pathlib.Path({str(pids / "child")!r}).write_text(str(os.getpid()))
{first}
grand = pathlib.Path({str(pids / "grand")!r})
subprocess.Popen([sys.executable, "-c", {GRANDCHILD!r}, str(grand){extra}], {wires})
while not (grand.exists() and grand.read_text()):
    time.sleep(0.02)
{last}
"""
    return py(code)


SAY_RESULT = f"print({RESULT!r}, flush=True)"
SAY_READY_AND_HANG = "print('ready', flush=True); time.sleep(60)"


def assert_both_dead(pids: Path) -> None:
    found = [int((pids / name).read_text()) for name in ("child", "grand")]
    end = time.monotonic() + 5
    while any(process_alive(p) for p in found) and time.monotonic() < end:
        time.sleep(0.05)
    assert [p for p in found if process_alive(p)] == []
    assert process.live_count() == 0


@pytest.fixture
def limits(monkeypatch):
    """Short orphan and drain limits; call it again to change one."""

    def set_(**values):
        for name, value in values.items():
            monkeypatch.setattr(process, name, value)

    set_(ORPHAN_QUIET_S=0.5, ORPHAN_LIMIT_S=2.0, DRAIN_QUIET_S=0.5, DRAIN_LIMIT_S=2.0)
    return set_


def stream(argv, cwd, **kw):
    lines: list[str] = []
    kw.setdefault("timeout_s", 60)
    kw.setdefault("on_line", lines.append)
    return run_process(argv, cwd=cwd, **kw), lines


# ---------- reading ----------


def test_only_a_newline_ends_a_line(tmp_path):
    text = "one\r\ntwo\n\nsep\u2028inside\nlast"
    out, lines = stream(py(f"import sys; sys.stdout.buffer.write({text!r}.encode())"), tmp_path)
    assert lines == ["one", "two", "", "sep\u2028inside", "last"]  # the last line has no newline
    assert out.stdout == text and out.returncode == 0 and not out.error


def test_a_character_split_across_two_reads_arrives_whole(tmp_path):
    code = """
import sys, time
for byte in "\\u2726 caf\\u00e9 \\U0001F389\\n".encode():
    sys.stdout.buffer.write(bytes([byte]))
    sys.stdout.buffer.flush()
    time.sleep(0.02)
"""
    out, lines = stream(py(code), tmp_path)
    assert lines == ["\u2726 caf\u00e9 \U0001F389"]
    assert "\ufffd" not in out.stdout


def test_a_result_line_over_2_mb_is_never_cut(tmp_path):
    code = "import json; print(json.dumps({'type': 'result', 'result': 'x' * 3_000_000}))"
    out, lines = stream(py(code), tmp_path)
    assert len(lines) == 1 and json.loads(lines[0])["result"] == "x" * 3_000_000
    assert len(out.stdout) > 3_000_000


def test_a_large_prompt_and_a_lot_of_stderr_do_not_deadlock(tmp_path):
    code = "import sys; d = sys.stdin.buffer.read(); sys.stderr.buffer.write(b'e' * 1_000_000); print(len(d))"
    out, lines = stream(py(code), tmp_path, stdin_text="\u00e9" * 600_000)
    assert lines == ["1200000"] and len(out.stderr) == 1_000_000


def test_raw_bytes_are_on_disk_before_the_line_is_parsed(tmp_path):
    raw = tmp_path / "steps" / "raw.jsonl"
    code = """
import sys, time
sys.stdout.buffer.write(b"one\\r\\n")
sys.stdout.buffer.flush()
time.sleep(0.2)
sys.stdout.buffer.write(b"two \\xff\\xfe\\n")
"""
    seen: list[tuple[str, bytes]] = []
    out = run_process(py(code), cwd=tmp_path, timeout_s=60, raw_stdout_path=raw,
                      on_line=lambda line: seen.append((line, raw.read_bytes())))  # fmt: skip
    assert [line for line, _ in seen] == ["one", "two \ufffd\ufffd"]
    assert seen[0][1].startswith(b"one\r\n") and seen[1][1].endswith(b"two \xff\xfe\n")
    assert raw.read_bytes() == b"one\r\ntwo \xff\xfe\n" and out.raw_error == ""


def test_a_raw_path_alone_also_streams(tmp_path):
    raw = tmp_path / "raw.jsonl"
    out = run_process(py("print('a'); print('b')"), cwd=tmp_path, timeout_s=60, raw_stdout_path=raw)
    assert raw.read_bytes().decode() == out.stdout and out.stdout.split() == ["a", "b"]


def test_a_full_disk_stops_the_raw_file_and_not_the_call(tmp_path, monkeypatch):
    class Full:
        def write(self, data):
            raise OSError("disk full")

        def close(self):
            pass

    monkeypatch.setattr(process, "open", lambda *a, **k: Full(), raising=False)
    out, lines = stream(py("print('ok')"), tmp_path, raw_stdout_path=tmp_path / "raw.jsonl")
    assert lines == ["ok"] and out.returncode == 0 and "disk full" in out.raw_error and not out.error


def test_streaming_a_missing_program_says_not_found(tmp_path):
    out, lines = stream(["definitely-not-a-real-exe-xyz"], tmp_path)
    assert out.not_found and lines == [] and process.live_count() == 0


# ---------- stopping ----------


def test_cancel_ends_a_streaming_child_and_its_grandchild(tmp_path):
    cancel = threading.Event()
    out = run_process(family(tmp_path, last=SAY_READY_AND_HANG), cwd=tmp_path, timeout_s=60, cancel=cancel,
                      on_line=lambda line: cancel.set())  # fmt: skip
    assert out.cancelled and not out.timed_out and out.stdout.strip() == "ready"
    assert_both_dead(tmp_path)


def test_timeout_ends_a_streaming_child_and_its_grandchild(tmp_path):
    out, lines = stream(family(tmp_path, last=SAY_READY_AND_HANG), tmp_path, timeout_s=4)
    assert out.timed_out and not out.cancelled and lines == ["ready"]
    assert_both_dead(tmp_path)


def test_an_interrupt_while_streaming_ends_the_whole_tree(tmp_path):
    def interrupt(line):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_process(family(tmp_path, last=SAY_READY_AND_HANG), cwd=tmp_path, timeout_s=60, on_line=interrupt)
    assert_both_dead(tmp_path)


@windows_only
def test_third_ctrl_c_ends_the_job_even_when_taskkill_does_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(process, "kill_tree", lambda proc: None)
    ready, result = threading.Event(), []
    thread = threading.Thread(target=lambda: result.append(run_process(
        family(tmp_path, last=SAY_READY_AND_HANG), cwd=tmp_path, timeout_s=60, on_line=lambda line: ready.set())), daemon=True)  # fmt: skip
    thread.start()
    assert ready.wait(30)
    assert process.kill_all_live() == 1
    thread.join(timeout=15)
    assert not thread.is_alive() and result[0].returncode not in (0, None)
    assert_both_dead(tmp_path)


def test_a_child_that_closes_its_output_and_hangs_still_times_out(tmp_path):
    python = getattr(sys, "_base_executable", sys.executable)  # the venv launcher would hold the pipes open itself
    out, _ = stream([python, "-c", "import os, time; os.close(1); os.close(2); time.sleep(60)"], tmp_path, timeout_s=2)
    assert out.timed_out and process.live_count() == 0


# ---------- orphans: the child has exited, something it started holds its pipes ----------


def test_a_silent_orphan_is_ended_and_the_call_succeeds(tmp_path, limits):
    t0 = time.perf_counter()
    out, lines = stream(family(tmp_path, first=SAY_RESULT), tmp_path)
    assert out.returncode == 0 and not out.timed_out and not out.cancelled and lines == [RESULT]
    assert 0.5 <= time.perf_counter() - t0 < 20  # it did wait: the pipe really was held
    assert_both_dead(tmp_path)


def test_a_chatty_orphan_cannot_hold_the_call_or_spoil_its_result(tmp_path, limits):
    limits(ORPHAN_QUIET_S=1.0, ORPHAN_LIMIT_S=1.5)
    t0 = time.perf_counter()
    out, lines = stream(family(tmp_path, first=SAY_RESULT, chatty=True), tmp_path)
    assert lines[0] == RESULT and "noise" in lines
    assert out.returncode == 0 and not out.timed_out and not out.cancelled
    assert 1.5 <= time.perf_counter() - t0 < 30
    assert_both_dead(tmp_path)


def test_output_already_read_is_kept_however_slowly_it_is_parsed(tmp_path, limits):
    limits(ORPHAN_QUIET_S=0.1, ORPHAN_LIMIT_S=0.2)
    write = "for i in range(40):\n    print(i, flush=True)\n    time.sleep(0.01)"
    lines: list[str] = []

    def slow(line):
        time.sleep(0.05)
        lines.append(line)

    out = run_process(family(tmp_path, first=write), cwd=tmp_path, timeout_s=60, on_line=slow)
    assert lines == [str(i) for i in range(40)] and out.stdout.split() == lines
    assert out.returncode == 0 and not out.timed_out
    assert_both_dead(tmp_path)


def test_the_time_limit_does_not_apply_once_the_child_has_exited(tmp_path, limits):
    limits(ORPHAN_QUIET_S=4.5, ORPHAN_LIMIT_S=20.0)
    t0 = time.perf_counter()
    out, lines = stream(family(tmp_path, first=SAY_RESULT), tmp_path, timeout_s=4)
    assert time.perf_counter() - t0 > 4  # the limit passed while the pipe was held
    assert not out.timed_out and out.returncode == 0 and lines == [RESULT]
    assert_both_dead(tmp_path)


def test_a_chatty_writer_the_job_cannot_end_still_does_not_hold_the_call(tmp_path, limits, monkeypatch):
    limits(ORPHAN_QUIET_S=1.0, ORPHAN_LIMIT_S=1.0, DRAIN_LIMIT_S=1.0)
    monkeypatch.setattr(winjob.Job, "terminate", lambda self: None)
    monkeypatch.setattr(winjob.Job, "close", lambda self: None)
    try:
        out, lines = stream(family(tmp_path, first=SAY_RESULT, chatty=True), tmp_path)
        assert lines[0] == RESULT and out.returncode == 0 and not out.timed_out
    finally:  # the point of the test is that it is still alive, so end it here
        os.kill(int((tmp_path / "grand").read_text()), signal.SIGTERM)
    assert_both_dead(tmp_path)


@windows_only
def test_what_a_child_leaves_running_is_ended_with_the_call(tmp_path):
    out, lines = stream(family(tmp_path, first=SAY_RESULT, holds_pipes=False), tmp_path)
    assert out.returncode == 0 and lines == [RESULT]
    assert_both_dead(tmp_path)


# ---------- the job ----------


@pytest.fixture
def started(monkeypatch):
    """Every Popen made while the test runs."""
    made: list[subprocess.Popen] = []

    class Recording(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    return made


def _refuse(error):
    def fail(*args):
        raise error

    return fail


def _marker_child(marker: Path) -> list[str]:
    return py(f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')")


@windows_only
@pytest.mark.parametrize("step", ["_assign", "_resume"])
def test_a_child_that_cannot_be_contained_never_runs(tmp_path, monkeypatch, started, step):
    monkeypatch.setattr(winjob, step, _refuse(winjob.ContainmentError("nope")))
    out, lines = stream(_marker_child(tmp_path / "ran.txt"), tmp_path, stdin_text="the prompt")
    assert out.error.startswith("could not contain ") and "so it was not run: nope" in out.error
    assert not out.not_found and out.returncode is None and lines == []
    (proc,) = started
    assert proc.poll() is not None and not process_alive(proc.pid)
    assert not (tmp_path / "ran.txt").exists() and process.live_count() == 0


@windows_only
def test_an_interrupt_while_containing_leaves_nothing_running(tmp_path, monkeypatch, started):
    monkeypatch.setattr(winjob, "_assign", _refuse(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        stream(_marker_child(tmp_path / "ran.txt"), tmp_path)
    (proc,) = started
    assert proc.poll() is not None and not (tmp_path / "ran.txt").exists() and process.live_count() == 0


@windows_only
def test_resume_fails_when_there_is_no_suspended_thread_to_wake(tmp_path):
    proc = subprocess.Popen(py("import time; time.sleep(30)"))
    try:
        with pytest.raises(winjob.ContainmentError, match="no suspended thread"):
            winjob._resume(proc.pid)
    finally:
        proc.kill()
        proc.wait(timeout=10)


@windows_only
def test_a_containment_failure_starts_no_cooldown_and_no_fallback(tmp_path, monkeypatch):
    calls = []

    class Contained(AgentAdapter):
        name = "claude"

        def run(self, request):
            calls.append(request.model)
            out = run_process(py("print(1)"), cwd=request.cwd, timeout_s=60, on_line=lambda line: None)
            return parse_process_json("claude", out, request.timeout_s)[1]

    monkeypatch.setattr(winjob, "_assign", _refuse(winjob.ContainmentError("nope")))
    routed = call_role("planner", lambda entry: AgentRequest(prompt="p", cwd=tmp_path), lambda name: Contained(), load_config())
    assert len(calls) == 1 and not routed.paused
    assert routed.result.error_kind == ErrorKind.EXIT_NONZERO and "could not contain" in routed.result.text
    assert budget.active_cooldowns() == []


def test_a_call_works_when_orch_is_already_inside_a_job(tmp_path):
    inner = """
import sys
from pathlib import Path
from orch.adapters.process import run_process

lines = []
out = run_process([sys.executable, "-c", "print('inner')"], cwd=Path.cwd(), timeout_s=60, on_line=lines.append)
print(out.returncode, repr(out.error), lines)
"""
    out, lines = stream(py(inner), tmp_path)  # the outer call puts that whole script in a job
    assert lines == ["0 '' ['inner']"] and out.returncode == 0
