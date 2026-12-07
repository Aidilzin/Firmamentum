"""The live status row (three widths) and the box showing a running job: events printed above the box while a line is typed."""

import threading
import time

import pytest

from orch import events as ev
from orch.shell.console import ShellConsole
from orch.shell.controller import Job, RunController
from orch.shell.toolbar import Activity, ToolbarData, status_row
from orch.theme import Theme
from shell_golden import check
from shell_helpers import make_session, no_real_cli, type_into_box  # noqa: F401

A = Theme("dark", color=False, ascii_=True)
DATA = ToolbarData(repo="demo", run_id="20261207T1556-fix", run_status="executing", tokens_5h=1200)
BASE = dict(role="builder", phase="building s2", started=100.0, step=2, of=3, step_id="s2")
STATES = {
    "working": Activity(**BASE),
    "stopping": Activity(**BASE, state="stopping", presses=1),
    "stopping_leave": Activity(**BASE, state="stopping", presses=2),
    "queued": Activity(**BASE, queued=2),
    "needs_you": Activity(**BASE, state="needs_you", note="approve s2 - /approve"),
}
WIDTHS = {"full": 110, "compact": 80, "minimal": 40}


def row(activity, width, reduced=False, now=183.0, theme=A):
    return "".join(t for _, t in status_row(DATA, activity, theme, width, now, reduced)).rstrip()


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("layout", WIDTHS)
def test_status_row_goldens(state, layout, tmp_path):
    text = row(STATES[state], WIDTHS[layout])
    assert len(text) <= WIDTHS[layout]
    check(f"status_{layout}_{state}", text + "\n", tmp_path)


def test_the_three_layouts_say_what_they_should():
    full, compact, minimal = (row(STATES["working"], w) for w in WIDTHS.values())
    assert "Maxwell building s2" in full and "2/3" in full and "1:23" in full and "Esc stop" in full and "repo demo" in full
    assert "Maxwell s2" in compact and "building" not in compact and "Esc stop" not in compact and "repo demo" in compact and "run " not in compact
    assert "2/3 1:23" in minimal and "Maxwell" not in minimal and "repo" not in minimal


def test_stopping_says_what_the_next_press_does():
    assert "stopping · Ctrl-C again: stop now" in row(STATES["stopping"], 110).replace(".", "·")
    assert "Ctrl-C again: leave" in row(STATES["stopping_leave"], 110) and "stopping" in row(STATES["stopping"], 80)


def test_queued_and_needs_you_show_in_the_row():
    assert "2 queued" in row(STATES["queued"], 110) and "2 queued" in row(STATES["queued"], 80)
    assert "needs you: approve s2" in row(STATES["needs_you"], 110) and "needs you" in row(STATES["needs_you"], 80)
    assert "[!] s2" in row(STATES["needs_you"], 40)


def test_reduced_motion_row_is_steady_within_a_second_and_unicode_keeps_the_demon_colour():
    assert row(STATES["working"], 110, reduced=True, now=183.0) == row(STATES["working"], 110, reduced=True, now=183.4)
    colour = Theme("dark", color=True)
    frags = status_row(DATA, STATES["working"], colour, 110, 183.0)
    assert any(style.startswith("fg:") and "Maxwell" in text for style, text in frags)


def test_fifty_events_while_typing_arrive_once_each_and_the_typed_line_is_intact(tmp_path):
    out: list[str] = []
    state = {}

    def setup(box, shell):
        console = ShellConsole(lambda: shell.session.theme, write=out.append, width=80)
        controller = RunController(console, shell)
        shell.controller = controller
        box.console, box.pump = console, controller.pump

        def work(ctx):
            for i in range(50):
                ctx.log(f"note {i:02d}")
                time.sleep(0.01)

        controller.start(Job("run", work))
        state["c"] = controller

    result, screen, _ = type_into_box(make_session(tmp_path), "make it so", setup=setup, wait=1.2)
    text = "".join(out)
    assert result == "make it so"
    assert [text.count(f"note {i:02d}") for i in range(50)] == [1] * 50
    assert not state["c"].active  # the box's own tick finished the job
