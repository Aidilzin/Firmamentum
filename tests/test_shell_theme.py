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
