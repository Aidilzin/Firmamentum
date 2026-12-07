"""Typing while a job works, in a real terminal: refused, answered at once, or queued (and Up takes it back)."""

from test_tty_run import ESC, start_job

UP, CTRL_C = "\x1b[A", "\x03"


def last_row(s):
    return s.text().split("\n")[-1]


def test_a_line_typed_during_a_job_is_queued_and_up_takes_it_back(tty):
    s = start_job(tty)
    s.type("/version")
    s.send("\r")
    s.wait_for("queued 1: /version")
    text = s.settle()
    assert "1 queued" in last_row(s) and "queued 1: /version" in text
    s.send(UP)
    text = s.settle()
    assert "› /version" in text and "1 queued" not in last_row(s)  # it is in the box again, no longer queued
    s.send(CTRL_C)
    s.settle()
    s.send(ESC)
    s.wait_for("CANCELLED")


def test_a_command_that_acts_on_the_run_is_refused_not_queued(tty):
    s = start_job(tty)
    s.type("/approve")
    s.send("\r")
    text = s.wait_for("waits for nothing")
    assert "/approve waits for nothing" in text and "queued" not in text.replace("1 queued", "x").split("approve")[-1]
    s.settle()
    assert "queued" not in last_row(s)


def test_status_answers_at_once_while_a_job_works(tty):
    s = start_job(tty)
    s.type("/usage")
    s.send("\r")
    s.wait_for("Usage, last")
    assert "Esc stop" in s.settle()  # still working
