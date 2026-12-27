"""Full-screen mode in a real pseudo-console: every way out gives the old terminal back (looked at from outside, through the Windows
console API), and the things a person does first."""

import re
import sys
import time

import pytest
from harness import LAUNCH
from test_tty_children import all_dead, hanging_tests, running_pids, slow_status
from test_tty_restore import BREAK, probe

CTRL_C, CTRL_D, PGUP, CTRL_END = "\x03", "\x04", "\x1b[5~", "\x1b[1;5F"
STOPPING = "Stopping, cleaning up (up to 5 s). Ctrl-C again to quit now."
SAME = ("title", "visible", "in_mode", "out_mode")
FULL = ["--fullscreen"]


def leave(tty, tmp_path, keys, repo_options=None, **env):
    return probe(tty, tmp_path, [sys.executable, str(LAUNCH), *FULL], keys, up="type / for commands", env=env, repo_options=repo_options)


def given_back(facts, t):
    """What orch printed on the old screen; everything else must be as it was."""
    before, after = facts["before"], facts["after"]
    assert {k: after[k] for k in SAME} == {k: before[k] for k in SAME}
    assert after["text"].startswith(before["text"]) and "type / for commands" not in t.text() and t.title == "OLD TITLE"
    for mode in (1000, 1002, 1006, 1049, 2004, 2026):
        assert t.raw.rfind(f"\x1b[?{mode}h") < t.raw.rfind(f"\x1b[?{mode}l") or f"\x1b[?{mode}h" not in t.raw, mode
    return after["text"][len(before["text"]) :].strip()


def start_a_run(t):
    t.settle()
    t.type("/run add storage\r")
    t.wait_for("[y/N]")
    t.type("y\r")
    t.wait_for("Esc stop")


@pytest.mark.parametrize("keys", ["/exit\r", CTRL_D], ids=["exit", "ctrl-d"])
def test_leaving_gives_the_terminal_back_with_one_closing_line(tty, tmp_path, keys):
    facts, t = leave(tty, tmp_path, lambda t: (t.settle(), t.type(keys)))
    said = given_back(facts, t)
    assert facts["code"] == 0 and said.startswith("orch closed") and "\n" not in said


def test_an_error_in_the_loop_gives_the_terminal_back_before_it_is_shown(tty, tmp_path):
    facts, t = leave(tty, tmp_path, lambda t: (t.settle(), t.type("/version\r")), ORCH_TTY_BREAK_LOOP="raise")
    assert facts["code"] == 1 and "the loop failed" in facts["after"]["text"]
    assert {k: facts["after"][k] for k in SAME} == {k: facts["before"][k] for k in SAME}


def test_the_third_ctrl_c_gives_the_terminal_back_within_half_a_second_and_then_cleans_up(tty, tmp_path):
    """The worker ignores the cancel, so cleaning up takes all of its five seconds; the terminal must not wait for that."""
    took = {}

    def keys(t):
        start_a_run(t)
        t.send(CTRL_C)
        t.send(CTRL_C)
        t.wait_for("leave")
        start = time.monotonic()
        t.send(CTRL_C)
        t.wait_for(STOPPING)
        took["back"] = time.monotonic() - start
        assert "old line 1" in t.text() and "type / for commands" not in t.text()
        t.wait_for("PROBE DONE", timeout=15)
        took["all"] = time.monotonic() - start

    facts, t = leave(tty, tmp_path, keys, ORCH_TTY_FAKE="stubborn")
    assert facts["code"] == 130 and given_back(facts, t) == STOPPING
    assert took["back"] < 0.5 and took["all"] < 9, took


def test_the_terminal_does_not_wait_for_a_git_that_is_still_finishing(tty, tmp_path):
    """git gets its two seconds, but after the terminal is back; then it and its child are gone."""
    options, _ = hanging_tests(tmp_path)
    pids = slow_status(tmp_path / "proj", tmp_path)
    took, found = {}, []

    def keys(t):
        start_a_run(t)
        found.extend(running_pids(pids))
        start = time.monotonic()
        for _ in range(3):
            t.send(CTRL_C)
        t.wait_for(STOPPING)
        took["back"] = time.monotonic() - start
        assert "old line 1" in t.text()
        t.wait_for("PROBE DONE", timeout=15)
        took["all"] = time.monotonic() - start

    facts, t = leave(tty, tmp_path, keys, repo_options=options, ORCH_TTY_FAKE="work")
    assert facts["code"] == 130 and given_back(facts, t).startswith(STOPPING)
    assert took["back"] < 0.5 and 1.5 < took["all"] < 9 and all_dead(found), took


def test_a_fourth_ctrl_c_ends_the_clean_up(tty, tmp_path):
    def keys(t):
        start_a_run(t)
        for _ in range(3):
            t.send(CTRL_C)
        t.wait_for(STOPPING)
        start = time.monotonic()
        t.send(CTRL_C)
        t.wait_for("PROBE DONE")
        assert time.monotonic() - start < 2.5  # the probe itself waits a little; the clean-up would take five seconds

    facts, t = leave(tty, tmp_path, keys, ORCH_TTY_FAKE="stubborn")
    assert facts["code"] == 130 and given_back(facts, t).startswith(STOPPING)


@pytest.mark.parametrize("running", [False, True], ids=["idle", "run"])
def test_ctrl_break_leaves_as_the_third_ctrl_c_does(tty, tmp_path, running):
    facts, t = leave(tty, tmp_path, lambda t: (start_a_run(t) if running else t.settle(), t.send(BREAK)), ORCH_TTY_FAKE="block")
    assert facts["code"] == 130 and given_back(facts, t) == STOPPING


def test_three_presses_leave_a_loop_that_stands_still(tty, tmp_path):
    def keys(t):
        t.settle()
        t.type("/version\r")
        t.wait_for("orch is not answering")
        for _ in range(3):
            t.send(CTRL_C)

    facts, t = leave(tty, tmp_path, keys, ORCH_TTY_BREAK_LOOP="stick")
    assert facts["code"] == 130 and given_back(facts, t) == STOPPING


def test_a_run_with_a_question_scrolls_and_answers(tty, tmp_path):
    """A run pauses for an answer; the pane scrolls while it works, the box and the row stay in place, and the tab title says it."""
    gate = tmp_path / "gate"
    t = tty(size=(24, 90), args=FULL, env={"ORCH_TTY_FAKE": "stream", "ORCH_TTY_GATE": str(gate), "ORCH_TTY_GAP": "0.05"})
    t.wait_for_prompt()
    where = next(i for i, r in enumerate(t.lines()) if "type / for commands" in r)
    assert where == 24 - 3
    t.type("/run add storage\r")
    t.wait_for("[y/N]")
    t.type("y\r")
    t.wait_for(re.compile(r"file_3\d\.py"))
    t.send(PGUP)
    time.sleep(0.5)
    still = t.lines()[: where - 1]
    time.sleep(1.0)
    assert t.lines()[: where - 1] == still and "type / for commands" in t.lines()[where]
    gate.write_text("x")
    t.wait_for("needs you")
    t.send(CTRL_END)
    t.wait_for("Which database?")
    assert "needs you" in t.title and "SENTINEL-WORDS" not in t.raw
    t.type("/exit\r")
    assert t.wait_exit() == 0


def test_a_window_that_gets_smaller_is_drawn_again(tty):
    t = tty(size=(30, 110), args=FULL)
    t.wait_for_prompt()
    for rows, cols in ((16, 60), (28, 100)):
        t.resize(rows, cols)
        end = time.monotonic() + 5
        while "type / for commands" not in t.lines()[rows - 3] and time.monotonic() < end:
            time.sleep(0.05)
        assert "type / for commands" in t.lines()[rows - 3] and t.text().count("type / for commands") == 1, t.text()
    t.type("/exit\r")
    assert t.wait_exit() == 0


def test_the_setting_opens_full_screen_with_the_last_session_and_the_flag_wins_over_it(tty):
    t = tty(args=["-c"], config_ui={"screen": "full"})
    t.wait_for_prompt()
    assert "\x1b[?1049h" in t.raw
    t.type("/repo\r")
    t.wait_for("* demo")
    t.type("/exit\r")
    assert t.wait_exit() == 0
    again = tty(args=["-c"], config_ui={"screen": "full"})
    again.wait_for("resumed: session of")
    again.type("/exit\r")
    assert again.wait_exit() == 0
    inline = tty(args=["shell", "--inline"], config_ui={"screen": "full"})
    inline.wait_for_prompt()
    assert "\x1b[?1049h" not in inline.raw and "could not start" not in inline.text()


def test_a_window_that_is_too_small_opens_inline_and_says_why(tty):
    t = tty(size=(9, 100), args=FULL)
    end = time.monotonic() + 10
    why = "Full-screen mode could not start (the window is 100x9; it needs 30x10); this is inline mode."
    while why not in t.raw and time.monotonic() < end:  # it scrolls out of so small a window at once
        time.sleep(0.05)
    assert why in t.raw and "\x1b[?1049h" not in t.raw
