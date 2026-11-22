"""Helpers for the shell tests: a tmp config, a Session, and a loop driven by a pipe with no terminal."""

from __future__ import annotations

import pytest
import yaml
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from orch.adapters import antigravity, claude_code
from orch.config import default_config_path
from orch.session import Session
from orch.shell import run_shell


@pytest.fixture
def no_real_cli(monkeypatch):
    """A shell test can never spend quota: both real adapters raise if they reach a process."""

    def boom(*a, **kw):
        raise AssertionError("a shell test tried to start a real CLI")

    monkeypatch.setattr(claude_code, "run_process", boom)
    monkeypatch.setattr(antigravity, "run_process", boom)


def make_config(tmp_path, repos: dict[str, str] | None = None, repo_options: dict | None = None):
    """A config.yaml in tmp_path; `repos` maps a name to a folder name made under tmp_path."""
    data = yaml.safe_load((default_config_path().parent / "config.yaml").read_text(encoding="utf-8"))
    repos = {"demo": "proj"} if repos is None else repos
    data["repos"] = {}
    for name, folder in repos.items():
        (tmp_path / folder).mkdir(exist_ok=True)
        data["repos"][name] = {"path": folder, "test_command": "pytest -q", **(repo_options or {})}
    f = tmp_path / "config.yaml"
    f.write_text(yaml.safe_dump(data), encoding="utf-8")
    return f


def make_session(tmp_path, repos: dict[str, str] | None = None, cwd=None, repo_options: dict | None = None, **kw) -> Session:
    cfg = make_config(tmp_path, repos, repo_options)
    return Session(config_path=cfg, cwd=cwd or tmp_path, env={}, db_path=tmp_path / "usage.db", ascii_=True, **kw)


def drive(session: Session, keys: str, show_home: bool = False) -> list[str]:
    """Type `keys` (use \\r for Enter) into the shell; returns what it wrote, one string per console print.
    The loop must see /exit (or Ctrl-D) in `keys`: a pipe that is never closed would block it forever."""
    said: list[str] = []
    with create_pipe_input() as pipe:
        pipe.send_text(keys)
        run_shell(session, input=pipe, output=DummyOutput(), write=said.append, show_home=show_home)
    return said
