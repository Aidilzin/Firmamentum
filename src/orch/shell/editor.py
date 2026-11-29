"""Ctrl+G: edit the input box's text in an external editor.

The editor is `$VISUAL`, else `$EDITOR`, else Notepad on Windows (`vi` elsewhere). The text goes to a temporary `.md` file that is
always deleted. The editor must wait until the file is closed; the new Windows 11 Notepad does not (it opens a tab in a window that
is already open and returns at once), so an editor that returns in under a second and left the file as it was is reported, and the
box keeps its text."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

QUICK_S = 1.0  # an editor that returns sooner than this without touching the file did not wait for it

RETURNED_AT_ONCE = (
    'The editor returned at once, so nothing was read. Set an editor that waits, e.g. $env:EDITOR = "code --wait".'
)

RunEditor = Callable[[list[str]], int]


@dataclass(frozen=True)
class EditResult:
    text: str | None  # the new text; None keeps what the box has
    warning: str | None = None


def editor_command(env: Mapping[str, str], platform: str | None = None) -> list[str]:
    """The editor and its arguments. A quoted path with spaces survives; backslashes are not escapes."""
    platform = sys.platform if platform is None else platform
    raw = (env.get("VISUAL") or env.get("EDITOR") or "").strip()
    if not raw:
        raw = "notepad" if platform == "win32" else "vi"
    words = shlex.split(raw, posix=False)
    return [w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]


def default_run_editor(argv: list[str]) -> int:
    """Run the editor on this console and wait. The program is looked up on PATH first, so `code` finds `code.cmd`."""
    found = shutil.which(argv[0])
    return subprocess.run([found or argv[0], *argv[1:]], check=False).returncode


def edit_text(text: str, env: Mapping[str, str], run: RunEditor = default_run_editor, clock: Callable[[], float] = time.monotonic,
              platform: str | None = None) -> EditResult:  # fmt: skip
    """Let the user edit `text`. Never raises; every problem is a warning and the box keeps its text."""
    argv = editor_command(env, platform)
    fd, name = tempfile.mkstemp(prefix="orch-", suffix=".md")
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        started = clock()
        try:
            code = run([*argv, str(path)])
        except OSError as e:
            return EditResult(None, f"Could not start the editor {argv[0]!r}: {e}. Set $env:EDITOR to one that waits, e.g. \"code --wait\".")
        elapsed = clock() - started
        if code != 0:
            return EditResult(None, f"The editor exited with code {code}; the line is unchanged.")
        try:
            new = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return EditResult(None, f"Could not read the edited text: {e}")
        new = new.replace("\r\n", "\n")
        if new == text:
            return EditResult(None, RETURNED_AT_ONCE if elapsed < QUICK_S else None)
        return EditResult(new.rstrip("\n"))
    finally:
        path.unlink(missing_ok=True)
