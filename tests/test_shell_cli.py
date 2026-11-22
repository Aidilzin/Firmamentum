"""`orch` and `orch shell` choose between the shell and the one-shot behaviour."""

import pytest
from typer.testing import CliRunner

from orch import cli
from shell_helpers import make_config, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr("orch.shell.run_shell", lambda session, **kw: calls.append(session) or 0)
    return calls


def _run(tmp_path, monkeypatch, args, *, terminal, env=None):
    monkeypatch.setenv("ORCH_CONFIG", str(make_config(tmp_path)))
    monkeypatch.delenv("ORCH_NO_SHELL", raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cli, "_is_terminal", lambda: terminal)
    return CliRunner().invoke(cli.app, ["--ascii", *args])


def test_no_terminal_prints_the_home_screen(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, [], terminal=False)
    assert r.exit_code == 0 and "Firmamentum" in r.output and opened == []


def test_a_terminal_opens_the_shell(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, [], terminal=True)
    assert r.exit_code == 0 and len(opened) == 1 and "Firmamentum" not in r.output


def test_orch_no_shell_keeps_the_home_screen(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, [], terminal=True, env={"ORCH_NO_SHELL": "1"})
    assert "Firmamentum" in r.output and opened == []


def test_shell_command_needs_a_terminal(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, ["shell"], terminal=False)
    assert r.exit_code == 2 and "needs a terminal" in r.output and opened == []


def test_shell_command_ignores_orch_no_shell(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, ["shell"], terminal=True, env={"ORCH_NO_SHELL": "1"})
    assert r.exit_code == 0 and len(opened) == 1


def test_the_shell_exit_code_is_passed_on(tmp_path, monkeypatch):
    monkeypatch.setattr("orch.shell.run_shell", lambda session, **kw: 7)
    assert _run(tmp_path, monkeypatch, [], terminal=True).exit_code == 7


def test_a_subcommand_never_opens_the_shell(tmp_path, monkeypatch, opened):
    r = _run(tmp_path, monkeypatch, ["version"], terminal=True)
    assert r.exit_code == 0 and opened == []


def test_the_shell_home_screen_uses_slash_commands(tmp_path):
    from orch import home as home_mod
    from orch.theme import Theme

    d = home_mod.HomeData(repos=["demo"], example_repo="demo")
    plain = "\n".join(str(t) for t in home_mod.render_home(d, Theme("dark", ascii_=True)))
    slash = "\n".join(str(t) for t in home_mod.render_home(d, Theme("dark", ascii_=True), shell=True))
    assert "orch plan" in plain and "/status" not in plain
    assert "/status" in slash and "orch plan" not in slash and "--repo" not in slash
