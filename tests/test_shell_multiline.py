from orch.shell.console import ShellConsole
from orch.shell.parse import Command, Task, parse_line
from orch.shell.registry import REGISTRY
from orch.theme import Theme
from shell_golden import check
from shell_helpers import drive, make_session, type_into_box


def test_ctrl_j_adds_a_line_and_enter_submits_both(tmp_path):
    result, screen, _ = type_into_box(make_session(tmp_path), "first line\nsecond line")
    assert result == "first line\nsecond line"
    assert any("first line" in r for r in screen) and any("second line" in r for r in screen)


def test_a_continuation_line_has_the_dim_mark_in_the_box(tmp_path):
    _, screen, _ = type_into_box(make_session(tmp_path), "one\ntwo")
    rows = [r for r in screen if "two" in r]
    assert rows and ". two" in rows[0]


def test_a_bracketed_paste_keeps_its_lines_as_one_input(tmp_path):
    result, _, _ = type_into_box(make_session(tmp_path), "\x1b[200~a\nb\r\nc\x1b[201~")
    assert result == "a\nb\nc"


def test_a_two_line_task_reaches_the_loop_as_one_line_with_its_newline(tmp_path):
    echoes: list[str] = []
    drive(make_session(tmp_path), "make slugify\nkeep digits\r/exit\r", echoes=echoes)
    assert echoes[0].splitlines()[1:] == ["> make slugify", ". keep digits"]  # one input, two echoed lines


def test_newlines_in_a_slash_line_are_spaces_and_a_task_keeps_them():
    cmd = parse_line("/status\nrun1\n--repo\ndemo", REGISTRY)
    assert isinstance(cmd, Command) and cmd.args == ("run1",) and cmd.values("--repo") == ("demo",)
    assert parse_line("fix a\nand b", REGISTRY) == Task("fix a\nand b")


def test_echo_marks_the_later_lines(tmp_path):
    out: list[str] = []
    ShellConsole(lambda: Theme("dark", color=False, ascii_=True), write=out.append, width=60).echo("make slugify\nkeep digits\nand more")
    check("echo_multiline", "".join(out), tmp_path)
    assert out[0].splitlines()[1:] == ["> make slugify", ". keep digits", ". and more"]
