"""`Terminal`: giving the old terminal back works whatever fails on the way. The real console is tested in tests/tty/test_tty_restore.py."""

import pytest
from prompt_toolkit.output import DummyOutput

from orch.shell import terminal as mod
from orch.shell.terminal import ALT_OFF, ALT_ON, Terminal


class Recorder(DummyOutput):
    def __init__(self, broken=()):
        self.wrote, self.broken = [], broken

    def write_raw(self, data):
        self.wrote.append(data)
        if "raw" in self.broken:
            raise OSError("gone")

    def set_title(self, title):
        self.wrote.append(f"title={title}")
        if "title" in self.broken:
            raise OSError("gone")


@pytest.fixture(autouse=True)
def console(monkeypatch):
    put_back = []
    monkeypatch.setattr(mod, "_read_modes", lambda: "MODES")
    monkeypatch.setattr(mod, "_read_title", lambda: "old")
    monkeypatch.setattr(mod, "_write_modes", put_back.append)
    return put_back


def test_the_old_screen_comes_back_once_and_after_the_mouse_is_off(console):
    out = Recorder()
    t = Terminal(out)
    t.enter()
    out.enter_alternate_screen()
    out.enable_mouse_support()
    t.restore()
    t.restore()
    said = "".join(out.wrote)
    assert said.count(ALT_ON) == said.count(ALT_OFF) == 1 and "?1003h" not in said
    assert said.index("\x1b[?1000l") < said.index(ALT_OFF) < said.index("title=old") and console == ["MODES"]


def test_an_application_that_left_by_itself_is_not_left_twice():
    out = Recorder()
    with Terminal(out):
        out.enter_alternate_screen()
        out.quit_alternate_screen()
    assert "".join(out.wrote).count(ALT_OFF) == 1


@pytest.mark.parametrize("broken", ["raw", "title"])
def test_a_step_that_fails_does_not_stop_the_others(console, broken):
    out = Recorder(broken=(broken,))
    with Terminal(out):
        pass
    assert "title=old" in out.wrote and console == ["MODES"]


def test_the_mouse_can_be_left_alone():
    out = Recorder()
    with Terminal(out, mouse=False):
        out.enable_mouse_support()
        assert out.wrote == []
