"""The shell in a real ConPTY (100x30): what a person sees and the window title. Fake adapters, no Docker, no real CLI."""

import re

import pytest

import tty_golden

CTRL_J, CTRL_R, CTRL_C = "\n", "\x12", "\x03"


def test_the_screen_is_cleared_on_launch_and_the_card_starts_at_the_top(tty):
    s = tty(env={"ORCH_TTY_PRELUDE": "1"})
    text = s.wait_for_prompt()
    assert "old line" not in text and s.lines()[0].startswith("╭")


def test_clear_on_start_false_keeps_what_was_on_the_screen(tty):
    s = tty(env={"ORCH_TTY_PRELUDE": "1"}, config_ui={"clear_on_start": False})
    text = s.wait_for_prompt()
    assert "old line 5" in text and "orch" in text


def test_card_box_and_status_row(tty, tmp_path):
    s = tty()
    s.wait_for_prompt()
    lines = s.lines()
    assert lines[0].startswith("╭") and "orch" in lines[1]
    assert any(line.startswith("│ › type / for commands") for line in lines)
    assert "repo demo" in s.lines()[len(s.text().splitlines()) - 1]
    tty_golden.check("launch", s, tmp_path)


def test_ctrl_j_makes_a_two_line_echo(tty):
    s = tty()
    s.wait_for_prompt()
    s.type("first")
    s.send(CTRL_J)
    s.type("second")
    s.send("\r")
    text = s.wait_for("second")
    first = next(i for i, line in enumerate(text.split("\n")) if "› first" in line)
    assert "second" in text.split("\n")[first + 1] and "second" not in text.split("\n")[first]


def test_a_paste_of_three_lines_is_one_input(tty):
    s = tty()
    s.wait_for_prompt()
    s.send("\x1b[200~alpha\nbravo\ncharlie\x1b[201~")
    s.wait_for("charlie")
    text = s.settle()
    assert "› alpha" in text and "… bravo" in text and "… charlie" in text  # all three are in the box, none was submitted
    assert "not built" not in text and "Error" not in text
    s.send(CTRL_C)
    s.settle()
    assert "charlie" not in s.text()


def test_ctrl_r_replaces_the_status_row_with_the_search_row(tty, tmp_path):
    s = tty(history=["/usage", "/status", "/runs"])
    s.wait_for_prompt()
    s.send(CTRL_R)
    s.type("sta")
    s.wait_for(re.compile("i-search", re.I))
    text = s.settle()
    assert "/ commands" not in text
    assert "› /status" in text and "type / for commands" not in text  # the box previews the match, not the placeholder
    tty_golden.check("search_row", s, tmp_path)
    s.send("\r")  # accepts the match into the box
    s.settle()
    assert "/status" in s.text()


def test_question_mark_prints_the_cheat_sheet(tty, tmp_path):
    s = tty()
    s.wait_for_prompt()
    s.send("?")
    s.wait_for("Ctrl+J")
    s.settle()
    tty_golden.check("cheat_sheet", s, tmp_path)


def test_the_tab_title_is_set_and_cleared(tty):
    s = tty()
    s.wait_for_prompt()
    assert s.title == "orch · demo"
    s.send("/exit\r")
    assert s.wait_exit() == 0
    s.settle()
    assert s.title == ""


@pytest.mark.parametrize("background", ["rgb:0000/0000/0000", "rgb:ffff/ffff/ffff", None])
def test_no_background_answer_is_left_in_the_box(tty, background):
    s = tty(background=background)
    text = s.wait_for_prompt()
    s.settle()
    assert s.osc11_queries == 1
    row = next(line for line in s.lines() if "type / for commands" in line)
    assert row.startswith("│ › type / for commands")
    assert not re.search(r"\]11|rgb:|\^\[", text)


@pytest.mark.parametrize("theme", ["mono", "high-contrast"])
def test_theme_commands_take_effect_on_a_dark_and_a_light_terminal(tty, theme):
    for background in ("rgb:0000/0000/0000", "rgb:ffff/ffff/ffff"):
        s = tty(background=background)
        s.wait_for_prompt()
        s.type(f"/theme {theme}")
        s.send("\r")
        text = s.wait_for(theme)
        s.settle()
        assert "Error" not in text and "unknown" not in text.lower()
        assert s.alive()
        s.send("/exit\r")
        s.wait_exit()
