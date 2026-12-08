"""The shell loop, driven by a pipe: no terminal, no real CLI."""

import time
from datetime import datetime

import pytest
from prompt_toolkit.history import FileHistory

from orch.shell.loop import MAX_HISTORY, CappedFileHistory
from shell_helpers import RUN_ID, drive, make_run, make_session, no_real_cli  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def test_help_then_exit(tmp_path):
    said = drive(make_session(tmp_path), "/help\r/exit\r")
    assert len(said) == 1 and "/exit" in said[0]


def test_quit_alias_and_ctrl_d_leave(tmp_path):
    s = make_session(tmp_path)
    assert drive(s, "/quit\r/help\r") == []  # nothing after /quit was read
    assert drive(s, "\x04/help\r") == []  # Ctrl-D on an empty line exits


def test_ctrl_c_clears_the_line_and_the_loop_goes_on(tmp_path):
    said = drive(make_session(tmp_path), "/exit\x03/help\r/exit\r")
    assert len(said) == 1 and "/exit" in said[0]  # the typed /exit was cleared, so /help still ran


def test_unknown_command_and_free_text(tmp_path):
    said = drive(make_session(tmp_path), "/nope\rmake slugify keep digits\r/exit\r")
    assert "Unknown command /nope." in said[0]
    assert "refusing to run" in said[1]  # a task needs a repo with a test command: refused before any question
    assert "/plan <task> still works" in said[2]


def test_empty_line_is_ignored(tmp_path):
    assert drive(make_session(tmp_path), "\r   \r/exit\r") == []


def test_backslash_continues_the_line(tmp_path):
    # "/ex" + "it" are joined with a space, so this is the unknown command "/ex it", not /exit
    said = drive(make_session(tmp_path), "/ex\\\r\\\rit\r/exit\r")
    assert len(said) == 1 and "Unknown command /ex." in said[0]


def test_each_typed_line_is_echoed_with_the_prompt_mark(tmp_path):
    echoes: list[str] = []
    drive(make_session(tmp_path), "/help\r\r  \r/exit\r", echoes=echoes)
    assert echoes == ["\n> /help\n", "\n> /exit\n"]  # ascii and NO_COLOR here; an empty line is not echoed


def test_a_continued_line_is_echoed_once_joined(tmp_path):
    echoes: list[str] = []
    drive(make_session(tmp_path), "/he\\\rlp\r/exit\r", echoes=echoes)
    assert echoes[0] == "\n> /he lp\n"


def test_history_is_written_next_to_the_usage_db(tmp_path):
    s = make_session(tmp_path)
    drive(s, "/help\r/exit\r")
    text = (tmp_path / "shell_history").read_text(encoding="utf-8")
    assert "+/help" in text and "+/exit" in text


def test_history_is_capped_when_opened(tmp_path):
    path = tmp_path / "h"
    h = FileHistory(str(path))
    for i in range(MAX_HISTORY + 10):
        h.store_string(f"line {i}")
    capped = CappedFileHistory(path)
    kept = list(capped.load_history_strings())  # newest first
    assert len(kept) == MAX_HISTORY
    assert kept[0] == f"line {MAX_HISTORY + 9}" and kept[-1] == "line 10"


def test_history_under_the_cap_is_left_alone(tmp_path):
    path = tmp_path / "h"
    FileHistory(str(path)).store_string("only")
    before = path.read_bytes()
    CappedFileHistory(path)
    assert path.read_bytes() == before


def test_a_quick_command_runs_through_the_real_loop_and_a_bad_line_does_not_stop_it(tmp_path):
    s = make_session(tmp_path)
    said = drive(s, "/repo demo\r/runs\r/run\r/runs --bogus\r/exit\r")
    assert said[0].startswith("repo: demo") and said[1] == "(no runs)\n"
    assert "/run needs task" in said[2] and "Unknown flag --bogus" in said[3]


def test_the_screen_is_cleared_once_before_the_card_unless_configured_off(tmp_path):
    clears: list[int] = []
    order: list[str] = []
    said = drive(make_session(tmp_path), "/exit\r", show_home=True, clear=lambda: (clears.append(1), order.append("clear")))
    assert clears == [1] and "Firmamentum" in "".join(said)
    off = tmp_path / "off"
    off.mkdir()
    clears.clear()
    drive(make_session(off, ui={"clear_on_start": False}), "/exit\r", show_home=True, clear=lambda: clears.append(1))
    assert clears == []
    drive(make_session(tmp_path), "/exit\r", show_home=False, clear=lambda: clears.append(1))
    assert clears == []  # nothing to clear when no card is printed


def test_the_shell_ends_with_one_quiet_line_that_counts_commands(tmp_path):
    farewell: list[str] = []
    said = drive(make_session(tmp_path), "/help\r\r/version\r/exit\r", farewell=farewell)
    assert farewell == ["orch closed | 3 commands\n"]  # ascii here: `|` instead of the middle dot; the empty line is not counted
    assert said and all("orch closed" not in chunk for chunk in said)
    one: list[str] = []
    drive(make_session(tmp_path), "\x04", farewell=one)  # Ctrl-D: no commands
    assert one == ["orch closed | 0 commands\n"]
    one.clear()
    drive(make_session(tmp_path), "/exit\r", farewell=one)
    assert one == ["orch closed | 1 command\n"]


def test_the_closing_line_names_the_last_run_and_its_status(tmp_path):
    make_run(tmp_path, status="paused")
    s = make_session(tmp_path)
    s.set_repo("demo")
    farewell: list[str] = []
    drive(s, "/exit\r", farewell=farewell)
    assert farewell == ["orch closed | 1 command | last run 20261121T1556 paused\n"]  # the short id, as in the status bar


def test_a_session_missing_its_exit_ends_when_the_input_runs_out(tmp_path):
    """The helper closes the pipe after the last key: EOF is read as Ctrl-D, so a test that forgot /exit does not hang."""
    session = make_session(tmp_path)
    session.set_repo("demo")
    for keys in ("/version\r", "/run fix the bug\r", "/run fix the bug\r\r"):  # the last two end inside a [y/N] question
        start = time.monotonic()
        drive(session, keys)
        assert time.monotonic() - start < 5, keys
