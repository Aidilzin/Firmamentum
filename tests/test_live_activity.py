"""The one-shot live view shows each demon's tool calls and the same activity row as the shell."""

from io import StringIO

import pytest
from rich.console import Console

from orch import cli, services, ui
from orch.events import AgentActivity, AgentFinished, PhaseChanged, StepFinished, StepStarted, freeze
from orch.executor import ExecOutcome
from orch.live import activity_of, activity_runs, follow
from orch.shell.toolbar import ToolbarData, status_row
from orch.theme import Theme
from orch.ui import LiveView, PlainView, make_view
from shell_golden import check

PLAIN = Theme("dark", color=False, ascii_=True)
UNICODE = Theme("dark", color=False)
WIDTHS = {"full": 110, "compact": 80, "minimal": 45}
CALLS = [("Read", "src/practice/text.py"), ("Edit", "src/practice/text.py"), ("Bash", "orch-test")]


def snapshot(status="running", phase="build"):
    steps = {
        "s1": {"title": "Read the module", "status": "done", "tokens": 20000},
        "s2": {"title": "Keep digits", "status": status, "phase": phase, "tokens": 0},
        "s3": {"title": "Docs", "status": "pending", "tokens": 0},
    }
    return freeze({"run_id": "r1", "status": "executing", "exec_tokens": 20000, "steps": steps})


def started(phase="build"):
    return StepStarted(seq=1, run_id="r1", meta=snapshot(phase=phase), step_id="s2", title="Keep digits", phase=phase)


def call(tool, target, more=0, quiet=False, role="builder"):
    return AgentActivity(2, "r1", snapshot(), "s2", role, 1, tool, target, quiet, more)


def view_at(width, theme=PLAIN, reduced=False):
    out = StringIO()
    ticks = [100.0]
    console = Console(file=out, width=width, force_terminal=False, color_system=None)
    view = LiveView({"builder": "claude:sonnet"}, console, clock=lambda: ticks[0], theme=theme, reduced_motion=reduced)
    return view, out, ticks


def frame(view):
    """What the live region shows now."""
    buf = StringIO()
    Console(file=buf, width=view.console.width, force_terminal=False, color_system=None).print(view._render())
    return "".join(line.rstrip() + "\n" for line in buf.getvalue().splitlines())


def row_of(view):
    return next((line for line in frame(view).splitlines() if line.startswith(("  * ", "  . ", "  + ", "  @ "))), "")


def busy(width, theme=PLAIN, reduced=False):
    view, out, ticks = view_at(width, theme, reduced)
    view.on_event(started())
    for tool, target in CALLS:
        view.on_event(call(tool, target))
    ticks[0] = 183.0
    return view, out


@pytest.mark.parametrize("layout", WIDTHS)
def test_one_shot_view_goldens(layout, tmp_path):
    view, out = busy(WIDTHS[layout])
    lines = "".join(line.rstrip() + "\n" for line in out.getvalue().splitlines())
    check(f"oneshot_{layout}", lines + frame(view), tmp_path)


def test_the_row_uses_the_shells_words_and_names_its_own_stop_key():
    for width in WIDTHS.values():
        view, _ = busy(width)
        shown = activity_of(*view._doing, started=view.t0)
        shell = "".join(t for _, t in status_row(ToolbarData("demo"), shown, PLAIN, width, 183.0))
        wanted = "".join(t for t, _, _ in activity_runs(shown, PLAIN, 183.0, width=width))
        assert wanted in shell
        assert row_of(view) == "  " + wanted.replace("Esc stop", "Ctrl-C stop")
    assert "Maxwell forging s2 . Bash orch-test . 2/3 . 1:23 . Ctrl-C stop" in row_of(busy(110)[0])
    assert "Esc" not in frame(busy(110)[0])


def test_the_tool_lines_are_the_shells_lines():
    view, out = busy(110, UNICODE)
    assert "  ◆ Maxwell ▸ Edit src/practice/text.py\n" in out.getvalue()
    view, out = busy(45, UNICODE)
    assert "  ◆ Edit text.py\n" in out.getvalue()


def test_a_burst_prints_no_line_for_quiet_calls_and_one_line_for_the_rest():
    view, out, _ = view_at(110)
    view.on_event(started())
    view.on_event(call("Read", "seen.py"))
    view.on_event(call("Read", "quiet.py", quiet=True))
    view.on_event(call("", "", more=7))
    text = out.getvalue()
    assert "Read seen.py" in text and "+7 more" in text and "quiet.py" not in text


def test_control_characters_never_reach_a_line_or_the_row():
    hostile = "a\x1b]0;pwned\x07\x1b[2J\rb\x9bc\nd.py"
    view, out, _ = view_at(110)
    view.on_event(started())
    view.on_event(call("Read" + hostile, hostile))
    text = out.getvalue() + frame(view)
    assert not any(c in text for c in "\x1b\x07\r\x9b") and out.getvalue().count("\n") == 1


def test_the_row_says_testing_while_orch_runs_the_tests():
    view, _, _ = view_at(110)
    view.on_event(started())
    view.on_event(call("Edit", "a.py"))
    view.on_event(PhaseChanged(3, "r1", snapshot(phase="tests"), "s2", "tests"))
    row = row_of(view)
    assert "testing s2 . 2/3" in row and "Maxwell" not in row and "forging" not in row and "a.py" not in row
    view.on_event(PhaseChanged(4, "r1", snapshot(phase="review"), "s2", "review"))
    assert "Loschmidt weighing s2" in row_of(view)


def test_there_is_no_row_before_a_step_after_it_ends_or_in_the_last_frame():
    view, out, _ = view_at(110)
    assert row_of(view) == ""
    view.on_event(started())
    assert row_of(view)
    view.on_event(StepFinished(5, "r1", snapshot(status="done"), "s2", None))
    assert row_of(view) == ""
    view, out, _ = view_at(110)
    with view:
        view.on_event(started())
    assert "total" in out.getvalue() and "forging" not in out.getvalue()
    assert view._activity_row(view.meta, 100.0) is None


def test_reduced_motion_holds_still_and_redraws_once_a_second():
    view, _ = busy(110, reduced=True)
    first = row_of(view)
    assert first.startswith("  @ Maxwell") and view.refresh_per_second == 1
    assert row_of(view) == first
    assert busy(110)[0].refresh_per_second == 6


def test_an_event_without_a_snapshot_keeps_the_one_shown():
    view, _ = busy(110)
    before = view.meta
    view.on_event(AgentFinished(seq=6, run_id="r1", meta={}, step_id="s2", role="builder", tokens=1, ok=True, error_kind=None))
    assert view.meta is before


def test_the_plain_view_prints_no_activity():
    out = []
    view = PlainView(out.append)
    view.on_event(started())
    view.on_event(call("Read", "a.py"))
    assert out == []


def test_follow_forgets_the_call_when_its_phase_ends():
    progress, latest = follow(started(), None, None)
    progress, latest = follow(call("Read", "a.py"), progress, latest)
    assert latest == ("builder", "Read a.py") and progress.word == "building"
    progress, latest = follow(PhaseChanged(3, "r1", snapshot(), "s2", "review"), progress, latest)
    assert latest is None and progress.role == "reviewer"


@pytest.mark.parametrize("reduced", [False, True])
def test_a_one_shot_run_passes_reduced_motion_to_the_view(monkeypatch, tmp_path, reduced):
    seen = {}

    def spy(*a, **kw):
        seen.update(kw)
        return PlainView(lambda s: None)

    class StubExecutor:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            return ExecOutcome("done", None, "ok")

    monkeypatch.setattr(cli, "make_view", spy)
    monkeypatch.setattr(services, "Executor", StubExecutor)
    monkeypatch.setattr(cli, "_install_sigint", lambda ex: None)
    monkeypatch.setattr(cli, "_emit_status", lambda *a, **k: None)
    monkeypatch.setattr(cli, "next_commands", lambda *a, **k: [])
    monkeypatch.setattr(cli, "load_meta", lambda d: {})

    class Cfg:
        roles = {}

        class ui:
            reduced_motion = reduced

    class Target:
        name = "demo"

    with pytest.raises(Exception):  # typer.Exit
        cli._drive(Target(), tmp_path, Cfg(), "start")
    assert seen["reduced_motion"] is reduced
    monkeypatch.setattr("orch.ui.is_interactive", lambda: True)
    assert make_view(False, print, {}, reduced_motion=True).reduced_motion
    assert ui.LiveView({}).reduced_motion is False
