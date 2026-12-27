"""Which screen the shell opens on (shell/screen.py) and how the command line says it."""

import pytest

from orch.config import Config, UiConfig
from orch.shell.screen import choose
from test_shell_cli import _run, opened_with  # noqa: F401  (a fixture)

WT = {"WT_SESSION": "x"}


def pick(flag=None, setting=None, env=WT, size=(100, 30), platform="win32", escapes=True):
    cfg = Config.model_construct(ui=UiConfig(screen=setting)) if setting else None
    return choose(flag, cfg, env, size, platform, lambda: escapes)


def test_inline_is_the_default_and_the_flag_wins_over_the_setting():
    assert pick() == pick(setting="inline") == pick(flag=False, setting="full") == (False, "")
    assert pick(setting="full") == pick(flag=True, setting="inline") == pick(flag=True) == (True, "")


@pytest.mark.parametrize("kw,why", [
    ({"env": {**WT, "TERM": "dumb"}}, "TERM=dumb"), ({"size": (29, 30)}, "29x30"), ({"size": (100, 9)}, "100x9"),
    ({"escapes": False}, "no escape sequences"),
])  # fmt: skip
def test_it_gives_way_with_a_reason_even_to_the_flag(kw, why):
    for ask in ({"flag": True}, {"setting": "full"}):
        full, reason = pick(**ask, **kw)
        assert not full and why in reason
    assert pick(**kw) == (False, "")  # nobody asked: nothing to say


def test_the_classic_window_needs_the_flag():
    assert pick(setting="full", env={}) == (False, "this is the classic console window; --fullscreen opens it anyway")
    assert pick(flag=True, env={}) == (True, "") and pick(setting="full", env={}, platform="linux") == (True, "")


@pytest.mark.parametrize("args", [["--fullscreen", "version"], ["--inline", "runs"]])
def test_the_flags_are_refused_with_a_command(tmp_path, monkeypatch, opened_with, args):  # noqa: F811
    r = _run(tmp_path, monkeypatch, args, terminal=True)
    assert r.exit_code == 2 and "only open the shell" in (r.output + r.stderr) and opened_with == []


def test_without_a_terminal_the_home_screen_is_shown_as_before(tmp_path, monkeypatch, opened_with):  # noqa: F811
    r = _run(tmp_path, monkeypatch, ["--fullscreen"], terminal=False)
    assert r.exit_code == 0 and "Firmamentum" in r.output and "--fullscreen needs a terminal" in (r.output + r.stderr) and opened_with == []
