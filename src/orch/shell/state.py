"""What the shell keeps beside the `Session`: the current run and where the history lives.

Owned by the main thread, like the `Session` it wraps."""

from __future__ import annotations

from pathlib import Path

from ..config import ConfigError
from ..runs import list_runs
from ..session import Session

HISTORY_FILE = "shell_history"  # next to usage.db, never inside a repo


class ShellSession:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.history_path: Path = session.db_path.parent / HISTORY_FILE
        self.run_id: str | None = self._newest_run()

    def repo_label(self) -> str:
        """The configured name of the session repo, else its folder name; `?` when the config cannot be read."""
        try:
            r = self.session.repo()
        except ConfigError:
            return "?"
        return r.name or r.path.name

    def _newest_run(self) -> str | None:
        try:
            runs = list_runs(self.session.repo().path)
        except ConfigError:
            return None
        return runs[0].run_id if runs else None
