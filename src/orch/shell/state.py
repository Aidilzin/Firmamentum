"""What the shell keeps beside the `Session`: the current run, where the history lives and the toolbar's cached numbers.

Owned by the main thread, like the `Session` it wraps."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .. import budget
from ..config import ConfigError
from ..runs import RunNotFound, find_run, is_stale, list_runs, load_meta
from ..session import Session
from .toolbar import ToolbarData

HISTORY_FILE = "shell_history"  # next to usage.db, never inside a repo
GLANCE_TTL_S = 30.0  # the toolbar never runs a query more often than this


class ShellSession:
    def __init__(self, session: Session, clock: Callable[[], float] = time.monotonic) -> None:
        self.session = session
        self.history_path: Path = session.db_path.parent / HISTORY_FILE
        self._clock = clock
        self._glance: tuple[float, ToolbarData] | None = None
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

    # ---- toolbar numbers ----
    def invalidate(self) -> None:
        """Forget the cached toolbar numbers (a command may have changed them)."""
        self._glance = None

    def glance(self) -> ToolbarData:
        """The idle toolbar's data. Cached for GLANCE_TTL_S; a failing query leaves that part empty, never the toolbar."""
        now = self._clock()
        if self._glance is not None and now - self._glance[0] < GLANCE_TTL_S:
            return self._glance[1]
        data = self._read_glance()
        self._glance = (now, data)
        return data

    def _read_glance(self) -> ToolbarData:
        tokens, cooldowns = 0, ()
        try:
            utc = datetime.now(timezone.utc)
            tokens = sum(r.tokens for r in budget.summary(utc - timedelta(hours=5), self.session.db_path))
            cooldowns = tuple(
                f"{c.agent}:{c.model} until {c.until.astimezone():%H:%M}" for c in budget.active_cooldowns(utc, self.session.db_path)
            )
        except Exception:  # an unreadable usage DB must not take the prompt down
            pass
        repo, status, off = None, None, False
        try:
            repo = self.session.repo()
            off = repo.sandbox == "off"
            if self.run_id:
                run_dir = find_run(repo.path, self.run_id)
                meta = load_meta(run_dir)
                status = f"{meta.get('status')} (stale)" if is_stale(run_dir, meta) else str(meta.get("status"))
        except (ConfigError, RunNotFound):
            pass
        return ToolbarData(
            repo=(repo.name or repo.path.name) if repo else "?",
            run_id=self.run_id, run_status=status, tokens_5h=tokens, cooldowns=cooldowns, sandbox_off=off,
        )  # fmt: skip
