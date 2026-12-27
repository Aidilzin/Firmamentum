"""What the shell keeps beside the `Session`: the current run, what is remembered between launches and the toolbar numbers.

Owned by the main thread, like the `Session` it wraps."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping, Protocol

from .. import budget
from ..adapters import default_get_adapter
from ..config import Config, ConfigError, ResolvedRepo, resolve_repo
from ..runs import RunNotFound, find_run, is_stale, list_runs, load_meta
from ..session import Session
from ..theme import THEME_NAMES, Theme
from .toolbar import Activity, ToolbarData
from .transcript import DIR_NAME as TRANSCRIPT_DIR
from .transcript import Transcript

HISTORY_FILE = "shell_history"  # next to usage.db, never inside a repo
PREFS_FILE = "shell.json"  # the last repo and theme; model overrides are never saved
GLANCE_TTL_S = 30.0  # the toolbar never runs a query more often than this


def load_prefs(path: Path) -> dict:
    """The remembered settings; a missing, unreadable or wrongly shaped file is an empty one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_prefs(path: Path, prefs: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:  # forgetting a preference is not worth stopping the shell
        tmp.unlink(missing_ok=True)


@dataclass(frozen=True)
class BoxState:
    """All the input box and Tab completion need to know. It is one record that never changes, so a thread that draws can hold it
    while the shell's own thread works; a newer one replaces it whole."""

    theme: Theme
    config: Config | None = field(compare=False)  # a loaded Config is replaced by a reload, never modified
    numbers: ToolbarData
    activity: Activity | None  # what the status row shows: the working job, or what waits for you
    working: bool  # the row moves (the demon's animation, the elapsed time)
    job_active: bool  # a job works: Esc stops it, Ctrl-C counts
    queue_waits: bool  # lines are queued
    run_id: str | None
    repo_arg: str | None
    cwd: Path
    env: Mapping[str, str] = field(compare=False)

    @property
    def reduced_motion(self) -> bool:
        return bool(self.config and self.config.ui.reduced_motion)

    def repo(self, arg: str | None = None) -> ResolvedRepo:
        """As `Session.repo`. Raises ConfigError."""
        if self.config is None:
            raise ConfigError("the config could not be read")
        return resolve_repo(self.config, arg or self.repo_arg, cwd=self.cwd)

    def find_run_dir(self, token: str | None, repo_arg: str | None = None) -> Path:
        return find_run_dir(self.repo(repo_arg), self.run_id, token, repo_arg)


class StateSource(Protocol):
    """Who gives the box its state: the ShellSession itself (one thread), or a record the loop thread keeps up to date."""

    def box_state(self) -> BoxState: ...


def find_run_dir(repo: ResolvedRepo, current: str | None, token: str | None, repo_arg: str | None = None) -> Path:
    """The run folder for `token`: an id or unique prefix, `@last` (the newest), or None for the `current` run.
    Raises RunNotFound with a message that says what to do."""
    if token == "@last":
        runs = list_runs(repo.path)
        if not runs:
            raise RunNotFound(f"no runs in {repo.name or repo.path}")
        return runs[0].path
    if token is None:
        if repo_arg:  # the current run belongs to the session repo
            raise RunNotFound("give a run id or @last when you use --repo")
        if not current:
            raise RunNotFound("no current run; /runs lists them, /use <run> picks one")
        token = current
    return find_run(repo.path, token)


class ShellSession:
    def __init__(self, session: Session, clock: Callable[[], float] = time.monotonic) -> None:
        self.session = session
        self.history_path: Path = session.db_path.parent / HISTORY_FILE
        self.prefs_path: Path = session.db_path.parent / PREFS_FILE
        self._clock = clock
        self._glance: tuple[float, ToolbarData] | None = None
        self._warned_light = False
        self.transcript: Transcript | None = None
        self._recorded_run: str | None = None
        self.choose: Callable[[str], str] = lambda question: ""  # a multiple-choice question; the loop sets the real one
        self.get_adapter = default_get_adapter  # name -> AgentAdapter; a test injects a fake (run_shell(get_adapter=...))
        self.controller = None  # the run controller (set by the loop); `activity` below is what it shows
        self.pause: Activity | None = None  # a finished job left something for you (approve, answer); shown until the run's state changes
        self.pause_run: str | None = None
        self.activity: Activity | None = None  # set by the run controller while a run works; shown in the status row
        self.repo_from_cwd = False  # True when the folder the shell opened in is inside a configured repo
        self._choose_launch_repo_and_theme()
        self.run_id: str | None = self.newest_run()

    # ---- what is remembered ----
    def _choose_launch_repo_and_theme(self) -> None:
        """The repo: the configured repo the current folder is in (the deepest one), else the remembered repo, else the folder.
        The theme: the remembered one, unless --theme or ORCH_THEME chose one."""
        prefs = load_prefs(self.prefs_path)
        self.repo_from_cwd = self._repo_from_cwd()
        if not self.repo_from_cwd:
            saved = prefs.get("repo")
            if isinstance(saved, str) and saved:
                try:
                    self.session.repo(saved)  # still there and still valid?
                    self.session.set_repo(saved)
                except ConfigError:
                    pass
        saved_theme = prefs.get("theme")
        if saved_theme in THEME_NAMES and not self.session.theme_chosen:
            self.session.set_theme(saved_theme)

    def _repo_from_cwd(self) -> bool:
        cfg = self.session.config_or_none
        if cfg is None:
            return False
        cwd, best = self.session.cwd, None
        for name, r in cfg.repos.items():
            root = (cfg.base_dir / r.path).resolve()
            if (cwd == root or root in cwd.parents) and (best is None or len(root.parts) > len(best[1].parts)):
                best = (name, root)
        if best is None:
            return False
        self.session.set_repo(best[0])
        return True

    def background_warning(self) -> str | None:
        """Said once per shell: the light theme is on a terminal that reported a dark background (it is hard to read)."""
        if self._warned_light or self.session.theme.name != "light" or self.session.background != "dark":
            return None
        self._warned_light = True
        return "The light theme is hard to read on a dark terminal background. /theme dark switches back."

    # ---- the transcript ----
    def repo_key(self) -> str | None:
        """What a transcript calls this repo: its configured name, else its folder."""
        try:
            r = self.session.repo()
        except ConfigError:
            return None
        return r.name or str(r.path)

    @property
    def transcript_dir(self) -> Path:
        return self.session.db_path.parent / TRANSCRIPT_DIR

    def keeps_transcript(self) -> bool:
        cfg = self.session.config_or_none
        return cfg is None or cfg.ui.keep_transcript

    def start_transcript(self) -> Transcript | None:
        """Open a transcript for the current repo (closing the previous one) unless `ui.keep_transcript` is false."""
        self.close_transcript()
        if self.keeps_transcript():
            self.transcript = Transcript.start(self.transcript_dir, self.repo_key(), self.session.env)
            self._recorded_run = None
            self.record_run()
        return self.transcript

    def close_transcript(self) -> None:
        if self.transcript is not None:
            self.transcript.close()
            self.transcript = None

    def record_run(self) -> None:
        """Write the current run id to the transcript when it changed since the last time."""
        if self.transcript is not None and self.run_id != self._recorded_run:
            self._recorded_run = self.run_id
            self.transcript.run(self.run_id)

    def remember(self, **values: str) -> None:
        save_prefs(self.prefs_path, {**load_prefs(self.prefs_path), **values})

    # ---- repo and runs ----
    def repo_label(self) -> str:
        """The configured name of the session repo, else its folder name; `?` when the config cannot be read."""
        try:
            r = self.session.repo()
        except ConfigError:
            return "?"
        return r.name or r.path.name

    def newest_run(self) -> str | None:
        try:
            runs = list_runs(self.session.repo().path)
        except ConfigError:
            return None
        return runs[0].run_id if runs else None

    def find_run_dir(self, token: str | None, repo_arg: str | None = None) -> Path:
        return find_run_dir(self.session.repo(repo_arg), self.run_id, token, repo_arg)

    # ---- what the box shows ----
    def box_state(self) -> BoxState:
        """The state of this moment. Only the thread that owns the session may ask."""
        s, c = self.session, self.controller
        return BoxState(
            theme=s.theme, config=s.config_or_none, numbers=self.glance(), activity=self.shown_activity, working=self.activity is not None,
            job_active=bool(c and c.active), queue_waits=bool(c and c.queue), run_id=self.run_id, repo_arg=s.repo_arg, cwd=s.cwd, env=s.env,
        )  # fmt: skip

    # ---- toolbar numbers ----
    def invalidate(self) -> None:
        """Forget the cached toolbar numbers (a command may have changed them)."""
        self._glance = None

    @property
    def shown_activity(self) -> Activity | None:
        """What the status row and the tab title show: the working job, else the pause of the run you are on."""
        if self.activity is not None:
            return self.activity
        return self.pause if self.pause is not None and self.pause_run == self.run_id else None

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
