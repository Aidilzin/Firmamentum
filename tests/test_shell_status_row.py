"""The status row under the input box: pure text, narrow trimming, the activity slot and the spinner frame."""

from orch.shell.state import ShellSession
from orch.shell.toolbar import Activity, ToolbarData, status_row
from orch.theme import Theme
from shell_helpers import make_session

UNI = Theme("dark", color=False)
ASCII = Theme("dark", color=False, ascii_=True)
DATA = ToolbarData("demo", run_id="20261121T155612Z-x", run_status="done", tokens_5h=698_000)


def row(data=DATA, activity=None, theme=UNI, width=100, now=0.0) -> str:
    return "".join(t for _, t in status_row(data, activity, theme, width, now))


def test_idle_row_has_the_hint_left_and_numbers_right():
    text = row()
    assert text.startswith("  / commands · ↑ history · Ctrl-D exit")
    assert text.endswith("repo demo · run 20261121T1556 done · 5h 698k") and len(text) == 100


def test_ascii_row():
    text = row(theme=ASCII)
    assert "up history" in text and "↑" not in text and " . " in text


def test_activity_slot_replaces_the_hint_with_spinner_demon_phase_and_elapsed():
    a = Activity("builder", "building s2", started=10.0)
    text = row(activity=a, now=10.0 + 42)
    assert text.startswith("  ") and "Maxwell building s2 · 0:42" in text and "commands" not in text
    assert row(activity=a, now=52.0).split()[0] == UNI.spinner(int(52 * 6))  # frame comes from `now`
    assert row(activity=a, now=0.0 + 10.0).startswith("  " + UNI.spinner(60))
    assert "1:05:09" in row(activity=Activity("builder", "x", 0.0), now=3909.0)


def test_spinner_frame_changes_with_time():
    a = Activity("builder", "building", 0.0)
    frames = {row(activity=a, now=t / 6)[2] for t in range(4)}
    assert len(frames) == 3  # · ✧ ✦ (✧ repeats)


def test_narrow_drops_cooldowns_then_5h_then_hint_then_run_but_keeps_repo():
    assert "cooldowns none" in row(width=130) and "cooldowns" not in row(width=100)  # cooldowns go first
    assert "5h 698k" in row(width=100) and "commands" in row(width=100)
    mid = row(width=80)
    assert "5h" not in mid and "commands" in mid and "run 20261121T1556 done" in mid  # then 5h
    low = row(width=60)
    assert "commands" not in low and "run 20261121T1556 done" in low  # then the hint
    tiny = row(width=30)
    assert "run" not in tiny and tiny.strip().startswith("repo demo")  # then the run
    assert all(len(row(width=w)) <= w for w in range(10, 140, 3))


def test_activity_is_never_dropped_before_the_numbers_but_is_cut_when_nothing_else_fits():
    a = Activity("builder", "building " + "x" * 80, 0.0)
    out = row(activity=a, width=60)
    assert len(out) <= 60 and "repo demo" in out


def test_sandbox_off_always_shows_and_cooldowns_show_when_set():
    d = ToolbarData("demo", sandbox_off=True, cooldowns=("claude:sonnet until 18:00",))
    assert "sandbox OFF" in row(d, width=100) and "claude:sonnet until 18:00" in row(d, width=140)
    assert "sandbox OFF" in row(d, width=45)


def test_the_shell_session_holds_the_activity_slot(tmp_path):
    shell = ShellSession(make_session(tmp_path))
    assert shell.activity is None
    shell.activity = Activity("scout", "scouting", 0.0)
    assert shell.activity.role == "scout"
