from orch.shell.cheatsheet import DURING_A_RUN, KEYS, cheat_sheet
from orch.shell.console import ShellConsole
from orch.theme import Theme
from shell_golden import check
from shell_helpers import drive, make_session, type_into_box


def _print(width: int) -> str:
    out: list[str] = []
    ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=out.append, width=width).print(cheat_sheet(Theme("dark", color=False, ascii_=True)))
    return "".join(out)


def test_the_sheet_names_every_key_the_box_handles():
    text = _print(100)
    for key in ("Enter", "Ctrl+J", "Ctrl+R", "Ctrl+G", "Esc", "Ctrl-C", "Ctrl-D", "Right", "Up / Down"):
        assert key in text, key
    assert "Tab completes" in text and len(text.strip().splitlines()) == len(KEYS) + len(DURING_A_RUN)


def test_cheatsheet_golden_80_and_50(tmp_path):
    check("cheatsheet_80", _print(80), tmp_path)
    check("cheatsheet_50", _print(50), tmp_path)
    assert all(len(row) <= 50 for row in _print(50).splitlines())


def test_question_mark_on_an_empty_line_prints_the_sheet_and_leaves_the_line_empty(tmp_path):
    shown: list[int] = []

    def setup(box, shell):
        box.show_sheet = lambda: shown.append(1)

    result, _, _ = type_into_box(make_session(tmp_path), "?", setup=setup, wait=0.6)
    assert shown == [1] and result == ""


def test_question_mark_inside_text_is_just_a_character(tmp_path):
    shown: list[int] = []

    def setup(box, shell):
        box.show_sheet = lambda: shown.append(1)

    result, _, _ = type_into_box(make_session(tmp_path), "why?", setup=setup, wait=0.4)
    assert result == "why?" and shown == []


def test_question_mark_in_a_question_box_is_a_character(tmp_path):
    result, _, _ = type_into_box(make_session(tmp_path), "?", plain=True)
    assert result == "?"


def test_the_loop_prints_the_sheet_above_the_box(tmp_path):
    said = drive(make_session(tmp_path), [(0.0, "?"), (0.8, "\r/exit\r")])
    assert any("Ctrl+R" in chunk and "history" in chunk for chunk in said)
