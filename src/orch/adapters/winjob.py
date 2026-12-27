"""An agent child and everything it starts, held together so that all of it can be ended at once.

Windows: a job object with KILL_ON_JOB_CLOSE. `taskkill /T` follows parent links, so it cannot find a grandchild whose parent
has already exited; a job can. The child is started suspended, put in the job and only then resumed, so it can start nothing
outside the job, and a child that cannot be put in one never runs at all. Elsewhere: the child's own process group.

The hook (.githooks/pre_commit_tests.py) has its own copy of the job setup: it runs outside the project, so they cannot share.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from typing import Callable

IS_WINDOWS = sys.platform == "win32"
KILLED_WAIT_S = 1.0  # how long a child that was killed before it ran may take to be gone


class ContainmentError(RuntimeError):
    """The child could not be put in a job or resumed. It was killed before it ran."""


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    CREATE_SUSPENDED = 0x00000004
    # A hidden console of its own: `claude` sets the title of the console it is in, and in ours that is the tab's title.
    _FLAGS = CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    _KILL_ON_JOB_CLOSE = 0x2000
    _EXTENDED_LIMIT_INFORMATION = 9
    _TH32CS_SNAPTHREAD = 0x00000004
    _THREAD_SUSPEND_RESUME = 0x0002

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]  # fmt: skip

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("Basic", _Basic), ("Io", _IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]  # fmt: skip

    class _ThreadEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        ]  # fmt: skip

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _declare(name: str, restype, *argtypes) -> None:
        fn = getattr(_k32, name)
        fn.restype, fn.argtypes = restype, list(argtypes)

    _declare("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
    _declare("SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _declare("AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
    _declare("TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
    _declare("CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    _declare("CreateToolhelp32Snapshot", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
    _declare("Thread32First", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
    _declare("Thread32Next", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
    _declare("OpenThread", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _declare("ResumeThread", wintypes.DWORD, wintypes.HANDLE)
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.restype, _ntdll.NtResumeProcess.argtypes = ctypes.c_long, [wintypes.HANDLE]

    def _failed(what: str, error: int | None = None) -> ContainmentError:
        return ContainmentError(f"{what} failed (Windows error {ctypes.get_last_error() if error is None else error})")

    def _create_job() -> int:
        handle = _k32.CreateJobObjectW(None, None)
        if not handle:
            raise _failed("CreateJobObject")
        info = _Extended()
        info.Basic.LimitFlags = _KILL_ON_JOB_CLOSE
        if not _k32.SetInformationJobObject(handle, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            _k32.CloseHandle(handle)
            raise _failed("SetInformationJobObject", error)
        return handle

    def _assign(job: int, process: int) -> None:
        if not _k32.AssignProcessToJobObject(job, process):
            raise _failed("AssignProcessToJobObject")

    def _resume(pid: int) -> None:
        """Resume the suspended main thread of `pid`. `Popen` has closed its handle, so it is found again by the process id."""
        snapshot = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
        if snapshot in (None, wintypes.HANDLE(-1).value):
            raise _failed("CreateToolhelp32Snapshot")
        lifted = False
        try:
            entry = _ThreadEntry()
            entry.dwSize = ctypes.sizeof(entry)
            more = _k32.Thread32First(snapshot, ctypes.byref(entry))
            while more:
                if entry.th32OwnerProcessID == pid:
                    thread = _k32.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                    if not thread:
                        raise _failed("OpenThread")
                    before = _k32.ResumeThread(thread)  # the suspend count it had; 1 means it runs now
                    error = ctypes.get_last_error()
                    _k32.CloseHandle(thread)
                    if before == 0xFFFFFFFF:
                        raise _failed("ResumeThread", error)
                    if before > 1:
                        raise ContainmentError("the child is still suspended after ResumeThread")
                    lifted = lifted or before == 1
                more = _k32.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snapshot)
        if not lifted:
            raise ContainmentError("no suspended thread was found in the child")


    def _resume_quick(process: int) -> None:
        """Resume a child by its process handle. Looking for its thread means a snapshot of every thread on the machine, which
        costs as much as a whole git call."""
        status = _ntdll.NtResumeProcess(process)
        if status < 0:
            raise ContainmentError(f"NtResumeProcess failed (status {status & 0xFFFFFFFF:#x})")


class Job:
    """What holds one child's tree. `terminate` and `close` may be called from any thread and more than once."""

    def __init__(self, handle: int | None = None, pgid: int | None = None) -> None:
        self.handle = handle
        self.pgid = pgid
        self.terminated = False
        self._lock = threading.Lock()

    def terminate(self) -> None:
        """End every process still in the job. Never raises."""
        with self._lock:
            self.terminated = True
            if self.handle is not None:
                _k32.TerminateJobObject(self.handle, 1)
            elif self.pgid is not None:
                try:
                    os.killpg(self.pgid, signal.SIGKILL)
                except OSError:
                    pass

    def close(self) -> None:
        """Let go of the job; on Windows this also ends whatever is still in it."""
        self.terminate()
        with self._lock:
            if self.handle is not None:
                _k32.CloseHandle(self.handle)
            self.handle = self.pgid = None


def _discard(proc: subprocess.Popen) -> None:
    """Kill and reap a child that never got to run, and close its pipes. Never raises."""
    try:
        proc.kill()
        proc.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


def spawn(
    argv: list[str], *, on_contained: Callable[[subprocess.Popen, Job], None] | None = None, quick: bool = False, **popen_kwargs
) -> tuple[subprocess.Popen, Job]:
    """`Popen(argv)` inside a job of its own and, on Windows, a hidden console of its own. `on_contained` is called
    once the child is held and before it runs. `quick` is for git, which runs dozens of times in a run.

    Raises what `Popen` raises when the program cannot be started, and ContainmentError when it cannot be contained; in both
    cases, and on any interrupt, nothing is left running."""
    if not IS_WINDOWS:
        proc = subprocess.Popen(argv, start_new_session=True, **popen_kwargs)
        job = Job(pgid=proc.pid)
        if on_contained is not None:
            on_contained(proc, job)
        return proc, job
    job = Job(handle=_create_job())
    proc = None
    try:
        proc = subprocess.Popen(argv, creationflags=_FLAGS, **popen_kwargs)
        _assign(job.handle, int(proc._handle))
        if on_contained is not None:
            on_contained(proc, job)
        try:
            _resume_quick(int(proc._handle)) if quick else _resume(proc.pid)
        except ContainmentError:
            if not job.terminated:
                raise
            try:  # it was killed between the two (the shell left at once): the caller gets a dead child, never a paused one
                proc.wait(timeout=KILLED_WAIT_S)
            except subprocess.TimeoutExpired:
                raise ContainmentError("the child was stopped before it ran and did not end; it was killed") from None
    except BaseException:
        if proc is not None:
            _discard(proc)
        job.close()
        raise
    return proc, job
