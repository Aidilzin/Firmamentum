"""Small types shared by the shell modules (kept apart so dispatch and the command modules need not import each other)."""

from __future__ import annotations

from typing import Callable

Confirm = Callable[[str], bool]  # ask a yes/no question; the default answer is No


class LeaveNow(Exception):
    """The third Ctrl-C during a run: leave the shell at once (the loop kills the children and returns 130)."""
