"""Shared subprocess runner: timeout, process-tree kill, UTF-8 capture. No shell is ever used.

Two paths. A plain call (docker, a test command) collects the output with `communicate()`. A streaming call (`on_line` or
`raw_stdout_path`, used for the agent CLIs) reads as the child writes. Both keep the child and everything it starts in a job with a
hidden console of its own (winjob.py): no child can retitle orch's terminal, change its key mode or wait for a key there."""

from __future__ import annotations

import codecs
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from . import winjob

IS_WINDOWS = sys.platform == "win32"
STDERR_TAIL_CHARS = 2000
POLL_S = 0.2  # how often a running child is checked for cancel and timeout

# Streaming calls only.
STREAM_POLL_S = 0.1
CHUNK_BYTES = 65536
QUEUE_CHUNKS = 256  # the pipes wait when this many chunks are unread
ORPHAN_QUIET_S = 2.0  # the child has exited but something it started holds a pipe: stop waiting after this long without output...
ORPHAN_LIMIT_S = 10.0  # ...or this long after the exit, however much is still being written
DRAIN_QUIET_S = 2.0  # once the job is ended: give up on a pipe that is still open after this long without output...
DRAIN_LIMIT_S = 10.0  # ...or after this long in all, which only a writer the job cannot reach could need


# Env for every child (workers and test runs) is built from an allow-list, so API keys, tokens and cloud credentials in
# your shell never reach agent-written test code. Names are compared upper-case (Windows env names are not case
# sensitive). Add more per repo with `env_passthrough` in config.yaml.
ENV_ALLOW = frozenset({
    "PATH", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME",
    # needed to start programs and find the user's folders on Windows; none of these hold secrets
    "PATHEXT", "COMSPEC", "WINDIR", "SYSTEMDRIVE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS", "OS", "LANG", "LC_ALL", "TERM", "TZ", "PYTHONUTF8", "PYTHONIOENCODING",
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH",
})  # fmt: skip
ENV_ALLOW_PREFIXES = ("UV_",)
ENV_ALWAYS_DROP_PREFIXES = ("ANTHROPIC_",)  # never reaches any child, even via env_passthrough
VENV_VARS = ("VIRTUAL_ENV", "VIRTUAL_ENV_PROMPT")


def child_env(extra_scrub: tuple[str, ...] = (), passthrough: tuple[str, ...] | list[str] = ()) -> dict[str, str]:
    """Env for every child process orch starts: only allow-listed names, plus `passthrough` (per-repo config).
    `ANTHROPIC_*` is always dropped, and so are venv markers and `extra_scrub`."""
    extra = {p.upper() for p in passthrough}
    drop = {d.upper() for d in (*VENV_VARS, *extra_scrub)}
    out: dict[str, str] = {}
    for k, v in os.environ.items():
        u = k.upper()
        if u in drop or u.startswith(ENV_ALWAYS_DROP_PREFIXES):
            continue
        if u in ENV_ALLOW or u.startswith(ENV_ALLOW_PREFIXES) or u in extra:
            out[k] = v
    return out


@dataclass
class ProcessOutput:
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    timed_out: bool = False
    cancelled: bool = False  # the caller set the cancel event; the child tree was killed
    not_found: bool = False
    elapsed_ms: int = 0
    error: str = ""  # spawn failure description, if any
    raw_error: str = ""  # the raw stdout file could not be written; the call itself went on

    @property
    def stderr_tail(self) -> str:
        return self.stderr[-STDERR_TAIL_CHARS:]


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill the child and all its descendants so no agent keeps running."""
    try:
        if IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


_LIVE: set[subprocess.Popen] = set()  # every child `run_process` has started and not yet finished
_JOBS: dict[subprocess.Popen, winjob.Job] = {}  # the job of each live child
_LIVE_LOCK = threading.Lock()


@contextmanager
def _contained(argv: list[str], **popen_kwargs) -> Iterator[tuple[subprocess.Popen, winjob.Job]]:
    """Start a child in a job of its own (`winjob.spawn`, which says what is raised) and keep it in the registry until the `with`
    body has ended. The job ends with it, and so does anything the child left running."""
    held: list[tuple[subprocess.Popen, winjob.Job]] = []

    def register(proc: subprocess.Popen, job: winjob.Job) -> None:
        held.append((proc, job))
        with _LIVE_LOCK:
            _LIVE.add(proc)
            _JOBS[proc] = job

    try:
        yield winjob.spawn(argv, on_contained=register, **popen_kwargs)
    finally:
        for proc, job in held:
            job.close()
            with _LIVE_LOCK:
                _LIVE.discard(proc)
                _JOBS.pop(proc, None)


def _start_error(name: str, e: Exception, out: ProcessOutput) -> ProcessOutput:
    """`out` saying why the child could not be started."""
    if isinstance(e, FileNotFoundError):
        out.not_found = True
        out.error = f"executable not found: {name} ({e})"
    elif isinstance(e, winjob.ContainmentError):
        out.error = f"could not contain {name}, so it was not run: {e}"
    else:
        out.error = f"failed to spawn {name}: {e}"
    return out


def live_count() -> int:
    with _LIVE_LOCK:
        return len(_LIVE)


def terminate_jobs() -> int:
    """End everything that runs in a job, at once and without waiting (the first step of `kill_all_live`). Returns how many jobs."""
    with _LIVE_LOCK:
        jobs = [job for proc in _LIVE if (job := _JOBS.get(proc)) is not None]
    for job in jobs:
        job.terminate()  # it also reaches what `taskkill /T` cannot: a grandchild whose parent has exited
    return len(jobs)


def kill_all_live() -> int:
    """Kill the process tree of every child that is running now (claude, agy, a test run, the docker CLI, and anything they
    started). For leaving the shell at once; the workers that own them see a killed child and end. Returns how many were killed."""
    with _LIVE_LOCK:
        procs = list(_LIVE)
    terminate_jobs()
    for proc in procs:
        kill_tree(proc)
    return len(procs)


class _Lines:
    """Cut a byte stream into lines for `on_line`. Only "\n" ends a line (U+2028 may sit inside a JSON string); a character
    split across two reads is kept until it is whole, and a line of any length is joined once, when its end arrives."""

    def __init__(self, on_line: Callable[[str], None]) -> None:
        self.on_line = on_line
        self.parts: list[str] = []
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def feed(self, data: bytes, final: bool = False) -> None:
        first, *rest = self.decoder.decode(data, final).split("\n")
        self.parts.append(first)
        for piece in rest:
            self._emit()
            self.parts.append(piece)
        if final and any(self.parts):  # the last line had no newline
            self._emit()

    def _emit(self) -> None:
        line = "".join(self.parts)
        self.parts.clear()
        self.on_line(line.removesuffix("\r"))


def _feed_stdin(pipe, data: bytes) -> None:
    try:
        pipe.write(data)
    except (OSError, ValueError):  # the child stopped reading
        pass
    finally:
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def _read_pipe(pipe, is_stderr: bool, chunks: queue.Queue, abandoned: threading.Event) -> None:
    """Hand every chunk of one pipe to the caller, then `None` for its end."""

    def put(data: bytes | None) -> None:
        while not abandoned.is_set():  # set only when nobody will read the queue again
            try:
                chunks.put((is_stderr, data), timeout=STREAM_POLL_S)
                return
            except queue.Full:
                pass

    try:
        while data := pipe.read1(CHUNK_BYTES):
            put(data)
    except (OSError, ValueError):
        pass
    finally:
        pipe.close()
        put(None)


def _stream(
    out: ProcessOutput, proc: subprocess.Popen, job: winjob.Job, *, stdin_text: str | None, deadline: float,
    cancel: threading.Event | None, on_line: Callable[[str], None] | None, raw_stdout_path: Path | None,
) -> None:  # fmt: skip
    """Run a contained child to its end, filling `out`. Every chunk that is read is written to the raw file, kept and parsed."""
    chunks: queue.Queue = queue.Queue(maxsize=QUEUE_CHUNKS)
    abandoned = threading.Event()
    stdout: list[bytes] = []
    stderr: list[bytes] = []
    lines = _Lines(on_line) if on_line is not None else None
    raw = None

    def take(is_stderr: bool, data: bytes) -> None:
        nonlocal raw
        if is_stderr:
            stderr.append(data)
            return
        if raw is not None:  # on disk before anything parses it
            try:
                raw.write(data)
                raw.flush()
            except OSError as e:
                out.raw_error = f"cannot write {raw_stdout_path}: {e}"
                try:
                    raw.close()
                except OSError:
                    pass
                raw = None
        stdout.append(data)
        if lines is not None:
            lines.feed(data)

    try:
        if raw_stdout_path is not None:
            try:
                raw_stdout_path.parent.mkdir(parents=True, exist_ok=True)
                raw = open(raw_stdout_path, "wb")
            except OSError as e:
                out.raw_error = f"cannot write {raw_stdout_path}: {e}"
        if stdin_text is not None:  # encoded here so Windows never turns LF into CRLF
            threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin_text.encode("utf-8")), daemon=True).start()
        for pipe, is_stderr in ((proc.stdout, False), (proc.stderr, True)):
            threading.Thread(target=_read_pipe, args=(pipe, is_stderr, chunks, abandoned), daemon=True).start()

        open_pipes = 2
        exited_at: float | None = None
        ended_at: float | None = None  # when we ended the job; from then on we only collect what is left
        last_data = time.perf_counter()
        while True:
            now = time.perf_counter()
            if exited_at is None and proc.poll() is not None:
                exited_at = last_data = now
            if exited_at is not None and not open_pipes:
                break
            if ended_at is None:
                if cancel is not None and cancel.is_set():
                    out.cancelled = end = True
                elif exited_at is None:
                    out.timed_out = end = now >= deadline
                else:  # something the child left behind holds a pipe; the child's own result stands
                    end = now - exited_at >= ORPHAN_LIMIT_S or (chunks.empty() and now - last_data >= ORPHAN_QUIET_S)
                if end:
                    job.terminate()
                    if exited_at is None:
                        kill_tree(proc)
                    ended_at = last_data = time.perf_counter()
            elif (chunks.empty() and now - last_data >= DRAIN_QUIET_S) or now - ended_at >= DRAIN_LIMIT_S:
                break  # something outside the job holds a pipe
            try:
                is_stderr, data = chunks.get(timeout=STREAM_POLL_S)
            except queue.Empty:
                continue
            if data is None:
                open_pipes -= 1
            else:
                take(is_stderr, data)
            last_data = time.perf_counter()

        for _ in range(chunks.qsize()):  # what is queued now; a writer still at it must not keep us here
            is_stderr, data = chunks.get_nowait()
            if data is not None:
                take(is_stderr, data)
        if lines is not None:
            lines.feed(b"", final=True)
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        out.returncode = proc.poll()
    except BaseException:  # Ctrl-C, SystemExit, a failing on_line: never leave the child running
        job.terminate()
        kill_tree(proc)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        abandoned.set()
        if raw is not None:
            try:
                raw.close()
            except OSError as e:
                out.raw_error = f"cannot write {raw_stdout_path}: {e}"
    out.stdout = b"".join(stdout).decode("utf-8", errors="replace")
    out.stderr = b"".join(stderr).decode("utf-8", errors="replace")


def _run_streaming(
    out: ProcessOutput, name: str, argv: list[str], *, cwd: Path, env: dict[str, str] | None, stdin_text: str | None,
    timeout_s: int, cancel: threading.Event | None, on_line: Callable[[str], None] | None, raw_stdout_path: Path | None,
) -> ProcessOutput:  # fmt: skip
    t0 = time.perf_counter()
    started = False
    try:
        with _contained(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as (proc, job):  # fmt: skip
            started = True
            _stream(out, proc, job, stdin_text=stdin_text, deadline=t0 + timeout_s, cancel=cancel, on_line=on_line,
                    raw_stdout_path=raw_stdout_path)  # fmt: skip
    except (OSError, winjob.ContainmentError) as e:
        if started:  # not a failed start
            raise
        return _start_error(name, e, out)
    out.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return out


def run_process(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout_s: int = 600,
    cancel: threading.Event | None = None,
    on_line: Callable[[str], None] | None = None,
    raw_stdout_path: Path | None = None,
) -> ProcessOutput:
    """Run one child. `cancel` is polled every POLL_S; when it is set the whole child tree is killed and the output
    comes back with `cancelled=True` (not `timed_out`).

    The child runs in a job, so nothing it starts outlives the call. With `on_line` or `raw_stdout_path` the call streams: each
    line of stdout is passed to `on_line` (on this thread) as it arrives, after its bytes are written to `raw_stdout_path`.
    A child that exits while something else still holds its pipes keeps its own result; that is not a timeout."""
    out = ProcessOutput()
    if cancel is not None and cancel.is_set():
        out.cancelled = True  # nothing is started
        return out
    exe = shutil.which(argv[0], path=(env or os.environ).get("PATH")) or argv[0]
    full = [exe, *argv[1:]]
    if on_line is not None or raw_stdout_path is not None:
        return _run_streaming(out, argv[0], full, cwd=cwd, env=env, stdin_text=stdin_text, timeout_s=timeout_s, cancel=cancel,
                              on_line=on_line, raw_stdout_path=raw_stdout_path)  # fmt: skip
    t0 = time.perf_counter()
    started = False
    try:
        with _contained(full, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as (proc, job):  # fmt: skip
            started = True
            stdout, stderr = _collect(out, proc, job, stdin_text=stdin_text, deadline=t0 + timeout_s, cancel=cancel)
    except (OSError, winjob.ContainmentError) as e:
        if started:
            raise
        return _start_error(argv[0], e, out)
    out.stdout = (stdout or b"").decode("utf-8", errors="replace")
    out.stderr = (stderr or b"").decode("utf-8", errors="replace")
    out.elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return out


def _collect(out: ProcessOutput, proc: subprocess.Popen, job: winjob.Job, *, stdin_text: str | None, deadline: float,
             cancel: threading.Event | None) -> tuple[bytes, bytes]:  # fmt: skip
    """Wait for a plain child, filling in how it ended; returns its stdout and stderr."""
    # Binary pipes: encode stdin ourselves so Windows never turns LF into CRLF.
    stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
    first = True
    try:
        while True:
            try:  # input goes in on the first call only; retrying after TimeoutExpired loses no output
                stdout, stderr = proc.communicate(
                    input=stdin_bytes if first else None, timeout=max(0.0, min(POLL_S, deadline - time.perf_counter()))
                )
                break
            except subprocess.TimeoutExpired:
                first = False
                if cancel is not None and cancel.is_set():
                    out.cancelled = True
                elif time.perf_counter() >= deadline:
                    out.timed_out = True
                else:
                    continue
                job.terminate()
                kill_tree(proc)
                try:
                    stdout, stderr = proc.communicate(timeout=10)
                except Exception:  # pipes held by orphans; give up on the remaining output
                    stdout, stderr = b"", b""
                break
    except BaseException:  # Ctrl-C, SystemExit, anything: never leave the child running
        job.terminate()
        kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise
    out.returncode = proc.returncode
    return stdout, stderr
