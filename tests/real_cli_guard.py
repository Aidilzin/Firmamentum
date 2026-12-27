"""No test may start the real claude or agy. `install()` wraps the one place every child process goes through; conftest.py calls it
for the suite and tty/launch.py for the orch that a terminal test starts.

Starting one raises, and it is also written down, because orch may turn the error into a line of output: the `no_real_agent_cli`
fixture then fails the test. A stand-in called claude or agy may run from the temp folder."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

REAL = {"claude", "agy"}
SHELLS = {"cmd", "powershell", "pwsh", "sh", "bash"}
LOG_ENV = "ORCH_TTY_REAL_CLI_LOG"  # a terminal test's orch writes its attempts to this file

attempts: list[str] = []


def _words(args) -> list[str]:
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        return [text] if Path(text).is_file() else [w.strip('"') for w in shlex.split(text, posix=False)]
    return [os.fsdecode(a) for a in args]


def _is_real(word: str) -> bool:
    path = Path(word)
    if path.stem.lower() not in REAL:
        return False
    return not (path.is_absolute() and path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()))


def real_cli(args) -> str | None:
    """The real CLI that `Popen(args)` would start, or None."""
    words = _words(args)
    if not words:
        return None
    candidates = words[:1]
    if Path(words[0]).stem.lower() in SHELLS:  # `cmd /c claude ...`
        candidates += [inner[0] for w in words[1:] if (inner := w.split())]
    return next((w for w in candidates if _is_real(w)), None)


def install() -> None:
    popen = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kw):
        found = real_cli(args) or (real_cli([kw["executable"]]) if kw.get("executable") else None)
        if found is not None:
            said = f"{os.environ.get('PYTEST_CURRENT_TEST', 'a test')} tried to start the real {Path(found).stem} ({found}); use a fake"
            attempts.append(said)
            if log := os.environ.get(LOG_ENV):
                with open(log, "a", encoding="utf-8") as f:
                    f.write(said + "\n")
            raise AssertionError(said)
        popen(self, args, *rest, **kw)

    subprocess.Popen.__init__ = guarded
