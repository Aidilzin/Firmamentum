"""RoundFrame drawn into a screen with no terminal."""

from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import FormattedTextControl

from orch.shell.frame import round_frame
from orch.theme import Theme
from shell_helpers import render_container


def draw(theme, title="", width=20):
    body = Window(FormattedTextControl("hello"), height=1)
    return render_container(round_frame(body, lambda: theme, lambda: title), width, 4)


def test_rounded_frame():
    assert draw(Theme())[:3] == ["╭" + "─" * 18 + "╮", "│ hello" + " " * 12 + "│", "╰" + "─" * 18 + "╯"]


def test_square_and_ascii_frames():
    assert draw(Theme(rounded=False))[0] == "┌" + "─" * 18 + "┐"
    out = draw(Theme(ascii_=True))
    assert out[0] == "+" + "-" * 18 + "+" and out[1].startswith("| hello") and out[1].endswith("|")


def test_title_sits_in_the_top_edge_and_the_frame_follows_the_width():
    assert draw(Theme(), "Run it?", 30)[0] == "╭ Run it? " + "─" * (30 - 11) + "╮"
    assert draw(Theme(), width=12)[0] == "╭" + "─" * 10 + "╮"


def test_edges_follow_the_theme_at_every_draw():
    t = {"v": Theme()}
    frame = round_frame(Window(FormattedTextControl("x"), height=1), lambda: t["v"])
    assert "─" in render_container(frame, 10, 3)[0]
    t["v"] = Theme(ascii_=True)
    assert "─" not in render_container(frame, 10, 3)[0] and "-" in render_container(frame, 10, 3)[0]
