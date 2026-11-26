"""Theme additions for the shell look: frames, prompt mark, spinner and the classic-console corner rule."""

import pytest

from orch.theme import BOXES, Theme, console_has_rounded_corners, resolve_theme


class Stream:
    encoding = "utf-8"


def test_box_follows_ascii_and_rounded():
    assert Theme().box() == BOXES["rounded"]
    assert Theme(rounded=False).box() == BOXES["square"]
    assert Theme(ascii_=True, rounded=False).box() == BOXES["ascii"]  # ascii beats the corner choice


def test_prompt_mark_and_spinner_have_an_ascii_form():
    assert Theme().prompt_mark() == "›" and Theme(ascii_=True).prompt_mark() == ">"
    assert [Theme().spinner(i) for i in range(4)] == ["·", "✧", "✦", "✧"]
    assert [Theme(ascii_=True).spinner(i) for i in range(4)] == [".", "+", "*", "+"]
    assert Theme().spinner(5) == Theme().spinner(1)  # wraps


@pytest.mark.parametrize(
    "platform, env, rounded",
    [
        ("win32", {}, False),  # PowerShell 5.1 / classic console host
        ("win32", {"WT_SESSION": "x"}, True),  # Windows Terminal
        ("win32", {"TERM_PROGRAM": "vscode"}, True),
        ("linux", {}, True),
        ("darwin", {}, True),
    ],
)
def test_rounded_corner_rule(platform, env, rounded):
    assert console_has_rounded_corners(env, platform) is rounded
    assert resolve_theme(env=env, stream=Stream(), platform=platform).rounded is rounded


def test_ascii_separator_is_a_bar_not_a_dash_but_the_title_keeps_its_dash():
    assert Theme().dot == "·" and Theme(ascii_=True).dot == "|"  # `5h 0 - 24h 0` would read as a range
    assert Theme().title_dot == "·" and Theme(ascii_=True).title_dot == "-"


def test_home_screen_tokens_line_and_the_demons_label(tmp_path):
    from orch import home
    from orch.config import load_config
    from shell_helpers import make_config

    cfg = load_config(make_config(tmp_path))
    d = home.build_home(cfg, db_path=tmp_path / "u.db")
    ascii_text = "\n".join(t.plain for t in home.render_home(d, Theme("dark", color=False, ascii_=True)))
    assert "5h 0 | 24h 0" in ascii_text and "orch - Firmamentum v2" in ascii_text
    rows = [line for line in ascii_text.splitlines() if "(planner)" in line or "(builder)" in line or "(scout)" in line]
    assert rows[0].startswith("demons") and all(not r.startswith("demons") for r in rows[1:])  # only the first row is labelled
    uni = "\n".join(t.plain for t in home.render_home(d, Theme("dark")))
    assert "5h 0 · 24h 0" in uni and "orch · Firmamentum v2" in uni and "demons" in uni
