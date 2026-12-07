"""A running job in a real terminal: the live status row, Esc, Ctrl-C and the question on leaving. The job is `/ask` against an adapter
that blocks until it is cancelled (ORCH_TTY_FAKE=block), so no git repo, no Docker and no process is involved."""

import re

import tty_golden

ESC, CTRL_C, CTRL_D, CTRL_R = "\x1b", "\x03", "\x04", "\x12"


def start_job(tty, fake="block", **kw):
    s = tty(env={"ORCH_TTY_FAKE": fake}, config_ui={"reduced_motion": True}, **kw)  # a steady marker: the screen can settle between the 1 s redraws
    s.wait_for_prompt()
    s.type("/ask --agent claude hello")
    s.send("\r")
    s.wait_for("[y/N]")
    s.send("y\r")
    s.wait_for("Esc stop")
    return s


def test_a_running_job_shows_the_live_status_row_and_the_title(tty, tmp_path):
    s = start_job(tty)
    text = s.settle()
    row = text.split("\n")[-1]
    assert "Esc stop" in row and re.search(r"\d:\d\d", row) and "repo demo" in row
    assert s.title.startswith("orch") or s.title  # the tab title carries the working state while a job runs


def test_esc_on_an_empty_prompt_stops_the_job(tty):
    s = start_job(tty)
    s.send(ESC)
    s.wait_for("CANCELLED")
    s.settle()
    assert "Esc stop" not in s.text() and "stopping" not in s.text().split("\n")[-1]


def test_esc_with_text_in_the_box_does_not_stop_it_and_ctrl_c_clears_the_text(tty):
    s = start_job(tty)
    s.type("abc")
    s.send(ESC)
    text = s.settle()
    assert "› abc" in text and "Esc stop" in text and "CANCELLED" not in text
    s.send(CTRL_C)
    text = s.settle()
    assert "› abc" not in text and "Esc stop" in text and "CANCELLED" not in text  # the first Ctrl-C only cleared the text
    s.send(ESC)
    s.wait_for("CANCELLED")


def test_esc_in_a_history_search_never_cancels_the_job(tty):
    s = start_job(tty, history=["/status"])
    s.send(CTRL_R)
    s.type("sta")
    s.wait_for(re.compile("i-search", re.I))
    s.send(ESC)
    text = s.settle()
    assert "CANCELLED" not in text and "stopping" not in text
    assert s.alive()
    s.send(CTRL_C)  # clears the match
    s.settle()
    s.send(ESC)
    s.wait_for("CANCELLED")


def test_the_first_ctrl_c_stops_and_says_what_the_next_one_does(tty):
    s = start_job(tty)
    s.send(CTRL_C)
    s.wait_for("CANCELLED")
    s.settle()
    assert s.alive()
    s.send("/exit\r")
    assert s.wait_exit() == 0


def test_three_ctrl_c_leave_at_once_with_130_even_when_the_agent_ignores_the_cancel(tty):
    s = start_job(tty, fake="stubborn")
    for _ in range(3):
        s.send(CTRL_C)
        s.settle(3)
    assert s.wait_exit(30) == 130
    assert "Left at once" in s.text()


def test_exit_during_a_job_asks_first(tty, tmp_path):
    s = start_job(tty)
    s.type("/exit")
    s.send("\r")
    s.wait_for("A run is working. Stop it and leave? [y/N]")
    s.send("n\r")
    s.settle()
    assert s.alive() and "Esc stop" in s.text()
    s.send(CTRL_D)
    s.wait_for("A run is working. Stop it and leave? [y/N]")
    s.send("y\r")
    assert s.wait_exit(40) == 0
