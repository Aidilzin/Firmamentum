from orch.shell.console import ShellConsole
from orch.shell.title import NEEDS_YOU, STOPPING, WORKING, TitleState, title_text
from orch.theme import Theme
from shell_helpers import drive, make_session

U = Theme("dark", color=False)
A = Theme("dark", color=False, ascii_=True)


def test_the_title_in_each_state():
    assert title_text("practice", None, U) == "orch · practice"
    assert title_text("practice", TitleState(WORKING, "builder", 2, 3), U) == "◆ 2/3 · orch · practice"
    assert title_text("practice", TitleState(WORKING, "reviewer"), U) == "↺ orch · practice"
    assert title_text("practice", TitleState(NEEDS_YOU), U) == "! needs you · orch · practice"
    assert title_text("practice", TitleState(STOPPING), U) == "stopping · orch · practice"


def test_ascii_titles_have_no_non_ascii_character():
    for st in (None, TitleState(WORKING, "builder", 1, 2), TitleState(NEEDS_YOU), TitleState(STOPPING)):
        assert title_text("practice", st, A).isascii()
    assert title_text("practice", TitleState(WORKING, "builder", 2, 3), A) == "# 2/3 - orch - practice"


def test_a_repo_name_cannot_put_an_escape_in_the_title():
    text = title_text("bad\x1b]0;evil\x07name", None, U)
    assert "\x1b" not in text and "\x07" not in text and "^[" in text


def test_the_console_writes_a_title_only_when_it_changed_and_clears_it():
    seen: list[str] = []
    c = ShellConsole(lambda: U, write=lambda s: None, title=seen.append)
    c.set_title("a")
    c.set_title("a")
    c.set_title("b")
    c.clear_title()
    assert seen == ["a", "b", ""]


def test_the_shell_sets_the_title_and_clears_it_on_exit(tmp_path):
    titles: list[str] = []
    drive(make_session(tmp_path, ui={"tab_title": True}, cwd=tmp_path / "proj"), "/exit\r", titles=titles)
    assert titles[0] == "orch - demo" and titles[-1] == ""  # the test theme is ASCII
    assert titles.count("orch - demo") == 1


def test_a_title_changes_when_the_repo_changes(tmp_path):
    titles: list[str] = []
    drive(make_session(tmp_path, repos={"demo": "proj", "other": "proj2"}, cwd=tmp_path / "proj"), "/repo other\r/exit\r", titles=titles)
    assert titles[:2] == ["orch - demo", "orch - other"]


def test_ui_tab_title_false_sets_nothing(tmp_path):
    titles: list[str] = []
    drive(make_session(tmp_path, ui={"tab_title": False}), "/exit\r", titles=titles)
    assert titles == []
