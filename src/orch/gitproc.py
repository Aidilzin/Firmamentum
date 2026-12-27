"""How orch runs git: hidden, never asking anything, and stoppable.

git gets a hidden console, closed stdin and a job of its own (winjob.py), like every other child. Nothing it starts may wait for
input that nobody can see: git's own prompt, the SSH prompt and the credential manager are turned off, so a password question fails
at once with git's own message. A signing program can still ask on the hidden console, so a commit has a time limit.

Ctrl-C does not reach git by itself any more. Whoever handles the key calls `hurry()`: every git that runs then has GIT_GRACE_S to
finish, because a git that is killed can leave an `index.lock`; after that it is ended with everything it started. A lock that was
left is named in the message and never deleted."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from .adapters import winjob

GIT_GRACE_S = 2.0  # what a running git gets to finish after a Ctrl-C
COMMIT_LIMIT_S = 60.0  # `git commit` may start a signing program
POLL_S = 0.1


class GitStopped(KeyboardInterrupt):
    """git did not finish in time after a Ctrl-C and was ended. Handled like the Ctrl-C itself; the text says what was left."""


class GitTimeout(RuntimeError):
    """git ran into its time limit and was ended."""


class _Running:
    def __init__(self, job: winjob.Job) -> None:
        self.job = job
        self.stop_at: float | None = None  # set by `hurry`


_RUNNING: set[_Running] = set()
LEFT_LOCKS: list[str] = []  # what to say about a lock file a killed git left, for whoever has no time to read the exception
_LOCK = threading.RLock()  # a signal handler may call `hurry` while this thread holds it


def git_env() -> dict[str, str]:
    """orch's environment for git, with every way of asking for input turned off. Your own SSH_ASKPASS (a window) is kept."""
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", SSH_ASKPASS_REQUIRE="force")
    env.setdefault("SSH_ASKPASS", "false")  # a program that answers nothing
    return env


def hurry(grace: float = GIT_GRACE_S) -> int:
    """A Ctrl-C: every git that runs now has `grace` seconds left. Safe from any thread and from a signal handler's thread; never
    waits. Returns how many there are."""
    with _LOCK:
        running = list(_RUNNING)
    stop_at = time.monotonic() + grace
    for r in running:
        r.stop_at = stop_at if r.stop_at is None else min(r.stop_at, stop_at)
    return len(running)


def running() -> int:
    with _LOCK:
        return len(_RUNNING)


def run_git(cwd: Path, *args: str, limit_s: float | None = None) -> tuple[int, bytes, bytes]:
    """Run git and return its exit code, stdout and stderr. OSError when git cannot be started, GitTimeout after `limit_s`,
    GitStopped when `hurry` ended it."""
    held: list[_Running] = []
    started = time.time()

    def register(proc: subprocess.Popen, job: winjob.Job) -> None:
        held.append(_Running(job))
        with _LOCK:
            _RUNNING.add(held[0])

    try:
        proc, job = winjob.spawn(["git", *args], on_contained=register, quick=True, cwd=cwd, env=git_env(), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # fmt: skip
        me = held[0]
        end = None if limit_s is None else time.monotonic() + limit_s
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=POLL_S)
                    return proc.returncode, out, err
                except subprocess.TimeoutExpired:
                    now = time.monotonic()
                    if me.stop_at is not None and now >= me.stop_at:
                        raise GitStopped(_ended(proc, job, cwd, args, started, "was stopped by Ctrl-C")) from None
                    if end is not None and now >= end:
                        raise GitTimeout(_ended(proc, job, cwd, args, started, f"did not finish in {limit_s:.0f} s and was stopped")) from None
        except (GitStopped, GitTimeout):
            raise
        except KeyboardInterrupt:  # the Ctrl-C landed on this very thread
            stop_at = time.monotonic() + GIT_GRACE_S
            while proc.poll() is None:  # in short waits, so that another Ctrl-C ends it at once
                if time.monotonic() >= stop_at:
                    raise GitStopped(_ended(proc, job, cwd, args, started, "was stopped by Ctrl-C")) from None
                time.sleep(POLL_S / 2)
            raise
    finally:
        for r in held:
            r.job.close()  # also ends git when we leave by an exception
            with _LOCK:
                _RUNNING.discard(r)


def _ended(proc: subprocess.Popen, job: winjob.Job, cwd: Path, args: tuple[str, ...], started: float, how: str) -> str:
    """End git and everything it started; the sentence that says so, with the lock it left (if any)."""
    job.terminate()
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    text = f"git {_verb(args)} {how}"
    lock = _left_lock(cwd, started)
    if lock:
        LEFT_LOCKS.append(f"{text}. It left {lock}: delete that file when no other git is working there")
    return text + (f". It left {lock}: delete that file when no other git is working there" if lock else "")


def _verb(args: tuple[str, ...]) -> str:
    """The git command without the `-c name=value` pairs before it."""
    rest = list(args)
    while len(rest) > 2 and rest[0] == "-c":
        rest = rest[2:]
    return rest[0] if rest else ""


def _left_lock(cwd: Path, started: float) -> Path | None:
    try:
        code, out, _ = run_git(cwd, "rev-parse", "--git-path", "index.lock", limit_s=5)
        lock = Path(cwd) / out.decode("utf-8", "replace").strip()
        return lock.resolve() if code == 0 and lock.is_file() and lock.stat().st_mtime >= started - 2 else None
    except (OSError, GitTimeout, KeyboardInterrupt):
        return None
