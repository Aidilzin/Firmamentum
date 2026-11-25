"""`orch --continue`: pick the transcript to continue, and put the shell back where it was.

Sessions are per repo, like `claude --continue`. Inside a configured repo the newest session of that repo is continued. Outside
every repo the newest session of any repo is, and the notice says which repo that was. The repo of each session is the first
line of its transcript, so there is no index to keep."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import ConfigError
from ..runs import RunNotFound, find_run
from . import transcript
from .state import ShellSession


@dataclass(frozen=True)
class Resume:
    saved: transcript.Saved | None  # None: nothing to show, start a new session
    notice: str | None  # one line for the user: what was picked, or why nothing was


def _label(shell: ShellSession) -> str:
    return shell.repo_key() or "?"


def choose(shell: ShellSession) -> Resume:
    """Find the session to continue and restore its repo and current run on `shell`. Never raises."""
    if not shell.keeps_transcript():
        return Resume(None, "Transcripts are off (ui.keep_transcript: false), so there is nothing to continue. Starting a new session.")
    root = shell.transcript_dir
    if shell.repo_from_cwd:
        path = transcript.newest(root, shell.repo_key())
        if path is None:
            return Resume(None, f"No earlier session for repo {_label(shell)}. Starting a new one.")
        saved = transcript.load(path)
        if saved is None:
            return Resume(None, f"The newest session for repo {_label(shell)} cannot be read. Starting a new one.")
        return _with_run(shell, saved, f"Continuing the newest session of repo {_label(shell)}.")
    path = transcript.newest(root, None)
    saved = transcript.load(path) if path is not None else None
    if saved is None:
        return Resume(None, "No earlier session. Starting a new one.")
    if saved.repo is None:
        return Resume(None, "The newest session has no repo. Starting a new one.")
    try:
        shell.session.repo(saved.repo)  # still configured, or still a folder?
        shell.session.set_repo(saved.repo)
    except ConfigError:
        return Resume(None, f"The newest session was in {saved.repo}, which is not available any more. Starting a new one.")
    shell.run_id = shell.newest_run()
    shell.invalidate()
    shell.remember(repo=saved.repo)
    return _with_run(shell, saved, f"This folder is in no configured repo, so continuing the newest session overall, in repo {_label(shell)}.")


def _with_run(shell: ShellSession, saved: transcript.Saved, notice: str) -> Resume:
    """Make the session's current run the shell's current run, when that run still exists."""
    if saved.run_id:
        try:
            find_run(shell.session.repo().path, saved.run_id)
            shell.run_id = saved.run_id
            shell.invalidate()
        except (RunNotFound, ConfigError):
            notice += f" Run {saved.run_id} no longer exists; the newest run is current."
    return Resume(saved, notice)
