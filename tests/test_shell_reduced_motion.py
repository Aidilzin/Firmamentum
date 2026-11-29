from orch.shell.inputbox import InputBox
from orch.shell.state import ShellSession
from orch.shell.toolbar import Activity, ToolbarData, status_row
from orch.theme import Theme
from shell_helpers import make_session

DATA = ToolbarData(repo="demo")
ACT = Activity("builder", "building s2", 100.0)


def text(row) -> str:
    return "".join(t for _, t in row)


def test_the_spinner_turns_with_the_clock_when_motion_is_allowed():
    theme = Theme("dark", color=False, ascii_=True)
    frames = {text(status_row(DATA, ACT, theme, 100, 100.0 + i / 6)).split()[0] for i in range(4)}
    assert frames == {".", "+", "*"}  # the ASCII twinkle


def test_with_reduced_motion_the_marker_is_steady_and_the_elapsed_time_still_counts():
    theme = Theme("dark", color=False, ascii_=True)
    a = text(status_row(DATA, ACT, theme, 100, 101.0, reduced_motion=True))
    b = text(status_row(DATA, ACT, theme, 100, 101.9, reduced_motion=True))
    assert a == b  # the same second, the same text: nothing moved
    c = text(status_row(DATA, ACT, theme, 100, 103.0, reduced_motion=True))
    assert a.split()[0] == c.split()[0] == "@" and "0:01" in a and "0:03" in c


def test_the_redraw_interval_follows_activity_and_the_config(tmp_path):
    box = InputBox(ShellSession(make_session(tmp_path)), None, None)
    assert box.refresh_seconds(False) is None and box.refresh_seconds(True) == 0.15
    quiet = InputBox(ShellSession(make_session(tmp_path, ui={"reduced_motion": True})), None, None)
    assert quiet.reduced_motion and quiet.refresh_seconds(True) == 1.0 and quiet.refresh_seconds(False) is None
