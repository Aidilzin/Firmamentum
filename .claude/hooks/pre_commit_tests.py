"""Claude Code PreToolUse hook: run the full suite before any `git commit`; block the commit if it fails.

Only exit code 2 blocks, so nothing here may fail open: every error, a test failure and a timeout all exit 2.
Only input that is clearly not a commit (or not a Bash call) exits 0.

It tests the WORKING TREE, not what is staged. So every commit must stage everything it changed, or the suite
can pass on files the commit does not contain.
"""

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

# Claude Code lets a command run when its hook is killed at the hook's own limit (900 s in settings.json): only exit 2 blocks.
# So this must give up, kill the tests and exit 2 well BEFORE that. (A hanging test used to get past a 840 s limit here: after the
# kill, subprocess.run waited for the pipes that pytest's workers still held, until Claude Code killed the hook. Five commits went in.)
TIMEOUT_S = int(os.environ.get("ORCH_HOOK_TIMEOUT_S") or 780)
COMMIT = re.compile(r"(^|[;&|(\s])git\s+((-[cC]\s+\S+|-\S+)\s+)*commit\b")


LOG_PATH = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "orch", "hook.log")


def log(line: str) -> None:
    """Append to %LOCALAPPDATA%/orch/hook.log, so it can be seen whether the hook fired at all. Never raises."""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass


def contain() -> None:
    """Put this process in a Windows job object that kills everything in it when the hook exits. pytest and its xdist workers
    then cannot outlive the hook (a timeout used to kill only `uv`; orphaned test trees were found after several commits)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    job = k.CreateJobObjectW(None, None)

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                    ("e", wintypes.DWORD), ("f", ctypes.c_ssize_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", IoCounters), ("p", ctypes.c_size_t), ("j", ctypes.c_size_t), ("pm", ctypes.c_size_t), ("pk", ctypes.c_size_t)]

    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
    ok = ok and k.AssignProcessToJobObject(job, k.GetCurrentProcess())
    if not ok:
        log(f"job object not set up (error {ctypes.get_last_error()}); leftover test processes are possible")
    _KEEP.append(job)  # the handle stays open until this process ends, which is what triggers the kill


_KEEP: list = []


def kill_tree(pid: int) -> None:
    """Kill `pid` and everything below it. Never raises."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)
        else:
            os.killpg(pid, 9)
    except Exception as e:  # noqa: BLE001
        log(f"kill_tree failed {e!r}")


def run_suite() -> tuple[int | None, str]:
    """Run the suite: (exit code, its output), or (None, what it printed so far) when it did not finish in TIMEOUT_S.
    The output goes to a file, not a pipe: nothing a stuck worker holds open can make this wait after the kill."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            ["uv", "run", "pytest", "-q", "-n", "4"], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
            env={k: v for k, v in os.environ.items() if k not in ("COLUMNS", "LINES")},  # Claude Code sets them (80x45): the shell would wrap there
        )  # fmt: skip
        try:
            code: int | None = proc.wait(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            kill_tree(proc.pid)
            code = None
        out.seek(0)
        return code, out.read().decode("utf-8", errors="replace")


def main() -> int:
    data = json.load(sys.stdin)
    command = (data.get("tool_input") or {}).get("command") or ""
    matched = bool(COMMIT.search(command))
    log(f"{'COMMIT' if matched else 'skip'} {command[:200]!r}")
    if not matched:
        return 0
    try:
        contain()
    except Exception as e:  # noqa: BLE001 - cleanup only; the tests still run
        log(f"contain failed {e!r}")
    code, text = run_suite()
    lines = text.strip().splitlines()
    try:  # the whole output of the last run, for when the 40 lines below are not enough
        with open(os.path.join(os.path.dirname(LOG_PATH), "hook-last.txt"), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass
    if code is None:
        log(f"timeout after {TIMEOUT_S} s: {(lines or [''])[-1][:100]}")
        print(f"Commit blocked: tests did not finish in {TIMEOUT_S} s (a hanging test?). Last output:\n" + "\n".join(lines[-40:]), file=sys.stderr)
        return 2
    log(f"pytest exit {code} in {os.getcwd()}: {(lines or [''])[-1]}")
    if code != 0:
        print(f"Commit blocked: `uv run pytest -q -n 4` failed (exit {code}).\n" + "\n".join(lines[-40:]), file=sys.stderr)
        return 2
    return 0


try:
    code = main()
except BaseException as e:  # noqa: BLE001 - nothing may fail open
    log(f"hook error {e!r}")
    print(f"Commit blocked: the test hook itself failed: {e!r}", file=sys.stderr)
    code = 2
log(f"exit {code}")
sys.exit(code)
