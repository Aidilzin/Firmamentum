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


@pytest.fixture
def opened_with(monkeypatch):
    calls = []
    monkeypatch.setattr("orch.shell.run_shell", lambda session, **kw: calls.append(kw) or 0)
    return calls


def test_dash_c_and_shell_dash_c_open_the_shell_in_continue_mode(tmp_path, monkeypatch, opened_with):
    assert _run(tmp_path, monkeypatch, ["-c"], terminal=True).exit_code == 0
    assert _run(tmp_path, monkeypatch, ["--continue"], terminal=True).exit_code == 0
    assert _run(tmp_path, monkeypatch, ["shell", "-c"], terminal=True).exit_code == 0
    assert [c.get("continue_session") for c in opened_with] == [True, True, True]


def test_a_plain_launch_does_not_continue(tmp_path, monkeypatch, opened_with):
    _run(tmp_path, monkeypatch, [], terminal=True)
    _run(tmp_path, monkeypatch, ["shell"], terminal=True)
    assert [c.get("continue_session") for c in opened_with] == [False, False]


def test_continue_with_a_subcommand_is_refused(tmp_path, monkeypatch, opened_with):
    r = _run(tmp_path, monkeypatch, ["-c", "version"], terminal=True)
    assert r.exit_code == 2 and "--continue only opens the shell" in (r.output + r.stderr) and opened_with == []


def test_continue_without_a_terminal_shows_the_home_screen_and_says_why(tmp_path, monkeypatch, opened_with):
    r = _run(tmp_path, monkeypatch, ["-c"], terminal=False)
    assert r.exit_code == 0 and "Firmamentum" in r.output and "--continue needs a terminal" in (r.output + r.stderr) and opened_with == []
