"""Which screen the shell opens on: the terminal's own (inline) or one of its own (full-screen), and when full-screen gives way."""

from __future__ import annotations

import os
import shutil
from typing import Callable, Mapping

from ..config import Config
from ..theme import console_has_rounded_corners

MIN_COLS, MIN_ROWS = 30, 10


def _has_escape_sequences() -> bool:
    if os.name != "nt":
        return True
    from prompt_toolkit.output.windows10 import is_win_vt100_enabled

    return is_win_vt100_enabled()


def choose(flag: bool | None, config: Config | None, env: Mapping[str, str], size: tuple[int, int] | None = None, platform: str | None = None,
           escapes: Callable[[], bool] = _has_escape_sequences) -> tuple[bool, str]:  # fmt: skip
    """(full-screen?, why not). The flag wins over `ui.screen`. A reason is given only when full-screen was asked for and cannot be."""
    if not (flag if flag is not None else config is not None and config.ui.screen == "full"):
        return False, ""
    if env.get("TERM") == "dumb":
        return False, "TERM=dumb"
    if not flag and not console_has_rounded_corners(env, platform):
        return False, "this is the classic console window; --fullscreen opens it anyway"
    cols, rows = size or shutil.get_terminal_size()
    if cols < MIN_COLS or rows < MIN_ROWS:
        return False, f"the window is {cols}x{rows}; it needs {MIN_COLS}x{MIN_ROWS}"
    if not escapes():
        return False, "this console has no escape sequences"
    return True, ""
