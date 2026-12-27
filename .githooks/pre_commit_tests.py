"""Git pre-commit hook: verify a clean working tree, then run the full test suite; block on any error.

Fail-closed by design:
- Unstaged changes (`git diff --quiet`) or non-ignored untracked files (`git ls-files --others --exclude-standard`)
  block immediately before pytest starts, so the gate tests exactly what is being committed.
- `uv run pytest -q -n 4` writes to a temp file (not a pipe) inside a Windows Job Object, with a timeout
  (`ORCH_HOOK_TIMEOUT_S`, default 720 s: a slow or busy laptop needs up to about 480 s).
- Any test failure, timeout, hang, or error in the hook itself exits non-zero (1).
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
import tempfile
import time

DEFAULT_TIMEOUT_S = 720
# What the outer shell or an agent's terminal sets and the tests must not see: sizes, terminal type and colour switches.
OUTER_SHELL = ("COLUMNS", "LINES", "TERM", "NO_COLOR", "FORCE_COLOR", "PY_COLORS", "GITHUB_ACTIONS", "TTY_COMPATIBLE", "TTY_INTERACTIVE")
LOG_PATH = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "orch", "hook.log")
_KEEP: list = []


def log(line: str) -> None:
    """Append to %LOCALAPPDATA%/orch/hook.log so hook runs and timings are auditable. Never raises."""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass


def contain() -> None:
    """Put this process in a Windows job object that kills every descendant when the hook exits."""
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
        _fields_ = [
            ("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
            ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
            ("f", ctypes.c_ssize_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("Basic", Basic), ("Io", IoCounters),
            ("p", ctypes.c_size_t), ("j", ctypes.c_size_t), ("pm", ctypes.c_size_t), ("pk", ctypes.c_size_t),
        ]

    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
    ok = ok and k.AssignProcessToJobObject(job, k.GetCurrentProcess())
    if not ok:
        log(f"job object not set up (error {ctypes.get_last_error()}); leftover test processes are possible")
    _KEEP.append(job)


def kill_tree(pid: int) -> None:
    """Kill `pid` and everything below it. Never raises."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)
        else:
            os.killpg(pid, 9)
    except Exception as e:  # noqa: BLE001
        log(f"kill_tree failed {e!r}")


def check_clean_tree() -> str | None:
    """Return an error message if unstaged changes or non-ignored untracked files exist, else None."""
    diff = subprocess.run(["git", "diff", "--quiet"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if diff.returncode != 0:
        names = subprocess.run(["git", "diff", "--name-only"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        files = [line for line in names.stdout.splitlines() if line.strip()]
        listing = "\n".join(f"  - {f}" for f in files[:20]) or "  (see `git status`)"
        return (
            "Commit blocked: unstaged changes are present in the working tree.\n"
            "Stage or stash them before committing so the test gate tests exactly what is being committed:\n"
            f"{listing}"
        )

    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if untracked.returncode != 0:
        return f"Commit blocked: `git ls-files` failed (exit {untracked.returncode}): {untracked.stderr.strip()}"
    files = [line for line in untracked.stdout.splitlines() if line.strip()]
    if files:
        listing = "\n".join(f"  - {f}" for f in files[:20])
        return (
            "Commit blocked: untracked files are present in the working tree.\n"
            "Stage or stash them before committing so the test gate tests exactly what is being committed:\n"
            f"{listing}"
        )
    return None


def clean_env(env) -> dict[str, str]:
    """`env` without OUTER_SHELL and without GIT_* (git commit sets GIT_INDEX_FILE, GIT_DIR and more, which leak into temp repos)."""
    return {k: v for k, v in env.items() if k not in OUTER_SHELL and not k.startswith("GIT_")}


def run_suite(timeout_s: int) -> tuple[int | None, str, float]:
    """Run `uv run pytest -q -n 4` into a temp file (no pipe); return (exit_code_or_None, output, elapsed_s)."""
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            ["uv", "run", "pytest", "-q", "-n", "4"],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
            env=clean_env(os.environ),
        )
        try:
            code: int | None = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                pass
            code = None
        elapsed = time.monotonic() - started
        out.seek(0)
        return code, out.read().decode("utf-8", errors="replace"), elapsed


def main() -> int:
    log(f"PRE-COMMIT start in {os.getcwd()}")
    dirty = check_clean_tree()
    if dirty is not None:
        log("blocked: dirty working tree (pytest not started)")
        print(dirty, file=sys.stderr)
        return 1

    raw_timeout = os.environ.get("ORCH_HOOK_TIMEOUT_S")
    timeout_s = int(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_S
    if timeout_s <= 0:
        raise ValueError(f"ORCH_HOOK_TIMEOUT_S must be positive, got {timeout_s}")

    try:
        contain()
    except Exception as e:  # noqa: BLE001 - cleanup only; the tests still run
        log(f"contain failed {e!r}")

    code, text, elapsed = run_suite(timeout_s)
    lines = text.strip().splitlines()
    try:
        with open(os.path.join(os.path.dirname(LOG_PATH), "hook-last.txt"), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass

    if code is None:
        log(f"timeout after {timeout_s} s (elapsed {elapsed:.1f} s): {(lines or [''])[-1][:120]}")
        print(
            f"Commit blocked: tests did not finish in {timeout_s} s (elapsed {elapsed:.1f} s; a hanging test?). Last output:\n"
            + "\n".join(lines[-40:]),
            file=sys.stderr,
        )
        return 1
    log(f"pytest exit {code} in {elapsed:.1f} s: {(lines or [''])[-1][:120]}")
    if code != 0:
        print(
            f"Commit blocked: `uv run pytest -q -n 4` failed (exit {code}, {elapsed:.1f} s).\n"
            + "\n".join(lines[-40:]),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except BaseException as e:  # noqa: BLE001 - nothing may fail open
        log(f"hook error {e!r}")
        print(f"Commit blocked: the pre-commit test hook itself failed: {e!r}", file=sys.stderr)
        exit_code = 1
    log(f"exit {exit_code}")
    sys.exit(exit_code)
