"""The shell loop, driven by a pipe: no terminal, no real CLI."""

from datetime import datetime

import pytest
from prompt_toolkit.history import FileHistory

from orch.shell.loop import MAX_HISTORY, CappedFileHistory
from shell_helpers import drive, make_session, no_real_cli  # noqa: F401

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
    assert "later step" in said[1]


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
