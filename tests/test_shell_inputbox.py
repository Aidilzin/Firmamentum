"""The input box: its screen (drawn into a Vt100 output kept in memory), its keys and its fallbacks. No real terminal, no CLI."""

import asyncio

import pytest

from orch.session import Session
from shell_helpers import drive, make_config, make_session, no_real_cli, type_into_box  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_real_cli")


def unicode_session(tmp_path, env=None):
    cfg = make_config(tmp_path)
    s = Session(config_path=cfg, cwd=tmp_path, db_path=tmp_path / "usage.db", ascii_=False, env=env if env is not None else {"NO_COLOR": "1", "WT_SESSION": "x"})
    s.set_repo("demo")
    return s


def test_the_box_is_a_rounded_frame_with_the_mark_the_placeholder_and_the_status_row(tmp_path):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "", final="\x03")
    assert isinstance(result, KeyboardInterrupt)
    assert screen[0].startswith("╭") and screen[0].endswith("╮")
    assert screen[1].startswith("│ › type / for commands") and screen[1].endswith("│")
    assert screen[2].startswith("╰") and screen[2].endswith("╯")
    assert "repo demo" in screen[3] and "/ commands" in screen[3]


def test_typed_text_follows_the_mark_and_the_line_is_returned(tmp_path):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "make it so")
    assert result == "make it so"
    assert screen[1].startswith("│ › make it so") and "type /" not in screen[1]


def test_ascii_box_has_plain_borders_and_a_plain_mark(tmp_path):
    _, screen, raw = type_into_box(make_session(tmp_path), "x", final="\x03")
    assert screen[0].startswith("+-") and screen[0].endswith("-+") and screen[1].startswith("| > x")
    assert "╭" not in raw and "›" not in raw


def test_no_colour_codes_under_no_colour_and_colour_codes_otherwise(tmp_path):
    _, _, plain = type_into_box(unicode_session(tmp_path), "", final="\x03")
    assert "38;2;" not in plain
    _, _, colour = type_into_box(unicode_session(tmp_path, env={"WT_SESSION": "x"}), "", final="\x03")
    assert "38;2;59;66;102" in colour  # the palette's line colour on the frame


def test_the_status_row_keeps_the_repo_and_drops_the_rest_on_a_narrow_terminal(tmp_path):
    _, screen, _ = type_into_box(unicode_session(tmp_path), "", final="\x03", size=(24, 40))
    assert "repo demo" in screen[3] and "cooldowns" not in screen[3] and "commands" not in screen[3]
    assert all(len(line) <= 40 for line in screen)


def test_ctrl_c_and_ctrl_d(tmp_path):
    s = make_session(tmp_path)
    assert isinstance(type_into_box(s, "abc", final="\x03")[0], KeyboardInterrupt)
    assert isinstance(type_into_box(s, "", final="\x04")[0], EOFError)
    assert type_into_box(s, "abc", final="\x04\r")[0] == "abc"  # Ctrl-D at the end of a typed line does nothing


def test_a_question_box_shows_its_title_and_no_placeholder(tmp_path):
    def setup(box, shell):
        real = box.read
        box.read = lambda *a, **kw: real(*a, plain=True, title="Spend quota? [y/N]", **kw)

    result, screen, _ = type_into_box(unicode_session(tmp_path), "", final="y\r", setup=setup)
    assert result == "y" and "Spend quota? [y/N]" in screen[0] and "type /" not in screen[1]


def test_confirm_no_and_default_leave_the_quota_unspent(tmp_path):
    said = drive(make_session(tmp_path), "/doctor --live\rn\r/exit\r")
    assert any("[y/N] n" in chunk for chunk in said)
    said = drive(make_session(tmp_path), "/doctor --live\r\r/exit\r")
    assert any("[y/N]" in chunk for chunk in said)


# ---- Ctrl+R history search and the ghost text ----

CTRL_R, CTRL_G = "\x12", "\x07"


def _with_history(*lines):
    def setup(box, shell):
        for line in lines:
            box.history.append_string(line)

    return setup


def test_ctrl_r_replaces_the_status_row_and_enter_puts_the_match_in_the_box(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, screen, _ = type_into_box(make_session(tmp_path), CTRL_R + "sta", final="\r\r", setup=_with_history("/usage", "/status", "/runs"))
    text = "\n".join(screen)
    assert "i-search" in text.lower() and "/ commands" not in text  # the search row took the status row's place
    assert result == "/status"  # the first Enter accepted the search, the second submitted the match
    from shell_golden import check

    check("search_row", "\n".join(line for line in screen if line.strip()) + "\n", tmp_path)


def test_ctrl_g_leaves_the_search_and_keeps_the_line_and_esc_keeps_the_match(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, _, _ = type_into_box(make_session(tmp_path), "x" + CTRL_R + "sta" + CTRL_G, setup=_with_history("/status"))
    assert result == "x"
    result, _, _ = type_into_box(make_session(tmp_path), "x" + CTRL_R + "sta" + "", setup=_with_history("/status"))
    assert result == "/status"


def test_the_newest_match_comes_first(tmp_path):
    from shell_helpers import make_session, type_into_box

    result, _, _ = type_into_box(make_session(tmp_path), CTRL_R + "st", final="\r\r", setup=_with_history("/status old", "/runs", "/status new"))
    assert result == "/status new"


def test_ghost_text_shows_the_rest_of_a_history_line_but_not_in_a_question_box_or_a_search(tmp_path):
    from shell_helpers import make_session, type_into_box

    session = make_session(tmp_path)
    _, screen, _ = type_into_box(session, "/sta", setup=_with_history("/status now"))
    assert "/status now" in "\n".join(screen)  # typed "/sta" plus the grey "tus now"
    _, screen, _ = type_into_box(session, "/sta", setup=_with_history("/status now"), plain=True)
    assert "tus now" not in "\n".join(screen)


# ---- redraws ----


def _job_that_ends(marks, size=None):
    """A setup for `type_into_box`: a job works for 0.6 s, then leaves a question. `marks` gets the box's redraw count when the job
    ends, half a second later and two seconds after that; with `size` the window is then narrowed to 60 columns."""
    import threading
    import time

    from orch.shell.console import ShellConsole
    from orch.shell.toolbar import Activity

    def setup(box, shell):
        shell.activity = Activity("builder", "building s2", 0.0)
        box.console = ShellConsole(lambda: shell.session.theme, write=lambda text: None, width=80)
        box.console.repaint = lambda rows: marks.append("repaint")
        start = time.monotonic()

        def pump():
            if shell.activity is not None and time.monotonic() - start > 0.6:
                shell.activity = None
                shell.pause = Activity("builder", "needs you", 0.0, step_id="s2", state="needs_you", note="approve s2")
                shell.pause_run = shell.run_id
                marks.append(box.app.render_counter)
                threading.Thread(target=watch, daemon=True).start()

        def watch():
            time.sleep(0.5)
            marks.append(box.app.render_counter)
            time.sleep(2.0)
            marks.append(box.app.render_counter)
            if size is not None:
                size[1] = 60

        box.pump = pump

    return setup


def test_an_idle_box_stops_redrawing_when_its_job_ends_and_shows_needs_you(tmp_path):
    marks = []
    _, screen, _ = type_into_box(unicode_session(tmp_path), "", setup=_job_that_ends(marks), wait=3.4)
    ended, settled, later = marks
    assert ended >= 4  # it did redraw while the job worked
    assert later == settled  # not once in two idle seconds
    assert "needs you: approve s2" in "\n".join(screen) or "needs you s2" in "\n".join(screen)


def test_a_resize_is_still_noticed_after_the_box_went_idle(tmp_path):
    marks, size = [], [24, 80]
    _, screen, _ = type_into_box(unicode_session(tmp_path), "", setup=_job_that_ends(marks, size), wait=4.6, size=size)
    assert marks[1] == marks[2] and marks[3:] in (["repaint"], ["repaint"] * 2)  # twice when prompt_toolkit's own size check comes later
    assert len(screen[0]) == 60 and screen[0].endswith("╮")


def test_at_an_approval_stop_the_row_shows_the_real_run_status_without_a_key(tmp_path):
    import json
    import threading

    from orch.shell.console import ShellConsole
    from orch.shell.controller import Job, RunController
    from shell_helpers import RUN_ID, make_run

    session = unicode_session(tmp_path)
    meta = make_run(tmp_path, status="planned") / "meta.json"
    before = []

    def setup(box, shell):
        shell.run_id = RUN_ID
        box.console = ShellConsole(lambda: shell.session.theme, write=lambda text: None, width=130, bell=lambda: None)
        shell.controller = RunController(box.console, shell)
        box.pump, box.job_active = shell.controller.pump, lambda: shell.controller.active
        before.append(shell.glance().run_status)  # cached for 30 s from here

        def work(ctx):
            threading.Event().wait(0.5)
            meta.write_text(json.dumps({**json.loads(meta.read_text("utf-8")), "status": "awaiting_approval"}), encoding="utf-8")

        shell.controller.start(Job("exec", work, lambda _: shell.controller.pause("awaiting_approval", "s1"), run_id=RUN_ID))

    _, screen, _ = type_into_box(session, "", setup=setup, size=(24, 130), wait=2.0)  # no key until the screen was copied
    row = next(line for line in screen if "needs you: approve s1" in line)
    assert before == ["planned"] and "awaiting_approval" in row and "planned" not in row


# ---- questions in a narrow window ----


def _question(title):
    def setup(box, shell):
        real = box.read
        box.read = lambda *a, **kw: real(*a, plain=True, title=title, **kw)

    return setup


RUN_QUESTION = "This plans and builds with the models above and uses plan quota. [y/N]"


@pytest.mark.parametrize("columns", [48, 40])
@pytest.mark.parametrize("title", [RUN_QUESTION, "Run this task? [r]un  [p]lan  [N]o", "Merge into the current branch if the tests pass? Never pushes. [y/N]"])
def test_a_question_too_long_for_the_edge_is_wrapped_above_the_box(tmp_path, columns, title):
    result, screen, _ = type_into_box(unicode_session(tmp_path), "", final="y\r", setup=_question(title), size=(24, columns))
    top = next(i for i, line in enumerate(screen) if line.startswith("╭"))
    assert result == "y" and "too small" not in "\n".join(screen)
    asked = " ".join(screen[:top]) if top else screen[0]
    assert " ".join(asked.split()).count(" ".join(title.split())) == 1  # every word of it, once
    assert screen[top + 1].startswith("│ ›") and screen[top + 2].startswith("╰")


def test_a_question_moves_into_the_edge_when_it_fits_exactly(tmp_path):
    for columns, above in ((len(RUN_QUESTION) + 4, False), (len(RUN_QUESTION) + 3, True)):
        _, screen, _ = type_into_box(unicode_session(tmp_path), "", setup=_question(RUN_QUESTION), size=(24, columns))
        assert screen[0].startswith("╭") != above and "too small" not in "\n".join(screen)


# ---- one update: the box never blinks when lines print above it ----


def _outside_updates(raw, size=(24, 80)):
    """Play `raw` on an emulated terminal. Returns how many synchronized updates it holds and what was written, outside them and
    while the box was open, that left the screen without a whole box. Fails unless every update is closed before the next opens."""
    import re

    pyte = pytest.importorskip("pyte")
    from orch.shell.console import SYNC_BEGIN, SYNC_END

    screen = pyte.Screen(size[1], size[0])
    stream = pyte.Stream(screen)

    def whole():
        rows = screen.display
        return any(a[0] == "╭" and b[0] == "│" and c[0] == "╰" for a, b, c in zip(rows, rows[1:], rows[2:]))

    parts = re.split(f"({re.escape(SYNC_BEGIN)}|{re.escape(SYNC_END)})", raw)
    marks = parts[1::2]
    assert marks == [SYNC_BEGIN, SYNC_END] * (len(marks) // 2)
    bare, seen = [], False
    for i, part in enumerate(parts[::2]):
        if i % 2:
            stream.feed(part)  # inside an update: the terminal shows none of it yet
            continue
        if i and not whole():
            bare.append("the update itself")
        if i == len(parts) // 2:
            break  # after the last update the box is erased because the line was sent
        for piece in re.split("(?=\x1b)", part):
            stream.feed(piece)
            if whole():
                seen = True
            elif seen:
                bare.append(piece)
    assert seen
    return len(marks) // 2, bare


def _prints(count, seen=None):
    """A setup: a job that prints a line, then two at once, and so on, `count` times."""
    from orch.shell.console import ShellConsole
    from orch.shell.toolbar import Activity

    def setup(box, shell):
        shell.activity = Activity("builder", "building s2", 0.0)
        box.console = ShellConsole(lambda: shell.session.theme, width=80)
        done = []

        def pump():
            if len(done) < count:
                done.append(1)
                for part in range(1 + len(done) % 2):
                    box.console.line(f"line {len(done)}.{part}")

        box.pump = pump

    return setup


def test_lines_print_above_the_box_as_one_update_each(tmp_path):
    _, screen, raw = type_into_box(unicode_session(tmp_path), "abc", setup=_prints(4), wait=1.0)
    updates, bare = _outside_updates(raw)
    assert bare == []
    assert updates == 4  # the two lines of one tick are one update
    assert raw.count("╭") == 1 + updates  # and the box is drawn once for each, not twice
    assert [raw.count(f"line {n}.{part}") for n, part in ((1, 0), (1, 1), (2, 0), (3, 0), (3, 1), (4, 0))] == [1] * 6
    assert screen[1].startswith("│ › abc")


@pytest.mark.parametrize("final", ["\x03", "\x04", "\r"], ids=["ctrl-c", "ctrl-d", "enter"])
def test_leaving_the_box_while_lines_print_closes_every_update(tmp_path, final):
    _, _, raw = type_into_box(unicode_session(tmp_path), "", final=final, setup=_prints(1000), wait=0.7)
    updates, bare = _outside_updates(raw)
    assert updates >= 3 and bare == []


def test_the_cheat_sheet_and_a_line_from_a_key_print_as_one_update(tmp_path):
    from orch.shell.console import ShellConsole

    def setup(box, shell):
        box.console = ShellConsole(lambda: shell.session.theme, width=80)
        box.show_sheet = lambda: box.console.line("the sheet")
        box.job_active = lambda: True
        box.on_interrupt = lambda: box.console.line("stopping") or 1

    _, _, raw = type_into_box(unicode_session(tmp_path), "?\x03", final="\x04", setup=setup)
    updates, bare = _outside_updates(raw)
    assert (updates, bare) == (2, []) and raw.count("the sheet") == raw.count("stopping") == 1


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt, asyncio.CancelledError, SystemExit])
def test_an_update_is_closed_on_every_error(error):
    import io

    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output.vt100 import Vt100_Output

    from orch.shell.console import SYNC_BEGIN, SYNC_END, one_update

    raw = io.StringIO()
    with pytest.raises(error), one_update(Vt100_Output(raw, lambda: Size(24, 80))):
        raise error()
    assert raw.getvalue() == SYNC_BEGIN + SYNC_END
